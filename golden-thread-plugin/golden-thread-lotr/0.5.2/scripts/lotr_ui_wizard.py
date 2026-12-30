#!/usr/bin/env python3
"""lotr_ui_wizard.py -- the server side of the LOTR page's connect-a-service wizard (gt-lotr 0.5.2, gt 0.23.0,
slices S2-S5 of Projects/golden-thread/lotr-wizard-spec-0.23.md).

    python3 lotr_ui_wizard.py prepare  < {"kind": "lotr-connect" | "lotr-manage", "payload": {...}[, "guided"]}
    python3 lotr_ui_wizard.py apply    < {"kind", "payload", "base", "change_sha256"[, "client"]}
    python3 lotr_ui_wizard.py attempt --id ATTEMPT        (16 hex)
    python3 lotr_ui_wizard.py test --id NAME@ZONE
    python3 lotr_ui_wizard.py source NAME ARGS_JSON      (gt's form sources, read-only)

Each prints ONE JSON object and exits 0; `"status"` in it is the HTTP status gt_ui answers with (200 when
absent). gt_ui runs it the way it runs a page's data script: no shell, `sys.executable -B -E -s`, a clean
environment (HOME, PATH, LANG), cwd the plugin folder, a time limit, the request on stdin, and the answer through
its own credential scrub. It never sees the session token, never reads a secret and never types into a terminal.

WHAT IT DOES
  prepare  checks a payload (exact key sets, shapes), the gateway (installed, not a hub client, the zone), the
           registry (the id unused for a connect, present for a manage) and the template (through
           `lotr setup NAME --id ID --plan --json`, read-only, which checks it first). -> {ok, summary,
           changes[], base, route, commands[]}. `summary` fits gt_ui's 150-character reason; `base` is what
           apply re-checks (the template's SHA-256 and the id still unused; for a manage, the connection
           entry's SHA-256), so a template or registry that changed after the Touch ID dialog is refused (409).
           P4 (wizard-ux-spec A2): service "url" ({service, id, url}) checks the address (https only; no user
           name, ?query or #fragment; no plainly private host). Wizard design v2 (S8), in this order: a service
           LOTR already knows, or your unfinished setup file for this address, is read from files (nothing is
           sent) and leads to `lotr setup NAME --id ID`; a setup file of that name for another address, or an
           address that cannot be stored exactly, is refused; otherwise, ONLY when `guided` is exactly false
           (gt_ui: the press came from the LOTR page, not from a guide or a form), the server is asked through
           `lotr onboard NAME --url URL --plan --json`, which is read-only and sends no credential. That is
           before the Touch ID, so it is limited: one probe per host per 30 s and 10 in 10 minutes, and a plan
           is kept 120 s for the same id and address (probe-stamps.json). The card is `changes`, and apply runs
           `lotr onboard NAME --url URL --expect ARCHETYPE:SCHEME`. With any other `guided` nothing is asked.
           Service "import" ({service, zone, servers})
           runs `lotr setup-all --no-probe --no-desktop` WITHOUT --apply (the read-only plan), keeps the chosen
           servers' rows as `base`, and leads to `setup-all --apply --no-desktop --only ID ...`, where lotr asks
           its own y/N. Both stay inside the lotr-connect kind, so gt_ui needs no new kind.
  apply    ONLY after gt_ui's presence check bound to `change_sha256` passed. Rechecks `base`. Then either:
           * terminal (connect; manage enable, sign-in, remove): writes the attempt files under
             ~/.claude/golden-thread/ui/lotr-wizard/ (mode 700) -- A.json (600) and the launcher A.command (700),
             built only from the server's argv, each word quoted with shlex.quote -- and opens a Terminal (iTerm
             when installed) on it with a FIXED argv: `open -a APP A.command`. The person answers lotr there: the
             hidden key prompt, "Run that program on this machine?", lotr's own person gate, the browser
             sign-in. No transcript is kept (owner, Q4): only lotr's result file A.result.json and the exit
             marker A.done. Mac only.
           * direct (manage disable, rename): runs `lotr connection set ID --enabled false` / `--label TEXT`
             itself (no person gate in lotr: turning off only narrows access; a label changes no access).
           Either way the run is journaled (gt core's gt_exec_audit, surface "wizard", with the optional `client`
           block gt_ui passes: the token's short hash, Origin, Host, remote address, approval method): begin
           BEFORE the Terminal opens or lotr runs, fail closed (503 journal-unavailable: nothing started, the
           command offered to copy); a direct run is finished here; a Terminal run answers its audit_id and gt_ui
           finishes it once, when the attempt's end is read (a window that does not open is finished here).
  attempt  reads one attempt: waiting, finished (with lotr's Report, scrubbed, and a reason and a fix from a
           FIXED table), or not finished (the terminal was closed early, or 30 minutes passed).
  test     `lotr status --check --connection ID --json`: one connection, one probe, read-only; one per
           connection per 10 s (429). -> {ok, state, word, plain, checked_at, ops{read, write, consent, deny}}.
  source   (gt 0.23.0, design 27 D10 F2) `source NAME ARGS_JSON`: one of gt's form sources, read-only:
           lotr.zones, lotr.connections {zone, tier}, lotr.ops {zone, connection, tier} (D8 W1's `lotr ops CONN
           --all`; without it `unavailable`), lotr.services, lotr.templates {zone}, lotr.imports {zone}. Each
           argument is checked by its own rule here (gt_form checked it first) before any argv is built.
           -> {ok, items[{value, label, ...}]} or {ok: false, state: "unavailable", why}.

WHY RUNNING THIS DIRECTLY GRANTS NOTHING: every command it builds is one any local process can already run with
lotr.py, and each keeps lotr's own gates (the key is typed only at the terminal's hidden prompt, a program runs
only after the person types y, turning a connection back on or removing one passes lotr's person gate). The
Touch ID that gt_ui asks before apply is the page's consent, not a replacement for those.

THE gt_ui WIRING (gt 0.23.0 core; not in this module -- gt_ui.py is gt's file):
  * parse_change: accept kinds "lotr-connect" and "lotr-manage" with a dict payload; Gate.needs_page is False
    for them (spec F5: they work with ui_claude_requests and ui_lock_landing both off).
  * Gate.prepare: run `prepare`; an answer with ok false is returned as its "status" with {"error"}; else keep
    the payload and `base` with the pending change, use `summary` for the reason and return `changes`.
  * Gate.apply: after the presence check passed (Mac only, as today), run `apply` with the stored kind,
    payload, base and the change's sha256; return its answer (status 409 on a changed base).
  * GET /api/lotr/attempt?id= -> `attempt --id`; POST /api/lotr/test {"id"} -> `test --id` (token and Origin; no
    presence: read-only). Both answers through clean_tree.
  * run_page_data: set GT_UI_LOTR_WIZARD=1 in the data script's environment once the above is wired; the page
    offers "Start in Terminal (Touch ID)", "Check it again" and the manage buttons only then, and otherwise stays
    the read-only S1 wizard (copy the command).
"""
import hashlib
import json
import math
import os
import re
import secrets
import shlex
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

LOTR_PY = HERE / "lotr.py"
KINDS = ("lotr-connect", "lotr-manage")
SERVICES = {"github": "github", "jira": "atlassian", "m365": "m365"}     # the template is fixed by the service
TITLES = {"github": "GitHub", "atlassian": "Jira", "m365": "Microsoft 365"}
RUNNERS = {"npx": ["npx", "-y"], "uvx": ["uvx"], "docker": ["docker", "run", "-i", "--rm"]}
PACKAGE = {                                    # the page's own rules (lotr.html LOTRW.PACKAGE), checked again here
    "npx": re.compile(r"^(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*@[0-9][0-9A-Za-z.+-]*$"),
    "uvx": re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?==[0-9][0-9A-Za-z.+!-]*$"),
    "docker": re.compile(r"^[a-z0-9][a-z0-9._/:-]*@sha256:[0-9a-f]{64}$"),
}
UNSAFE = re.compile(r"[\s;|&$<>`\"'\\(){}*?!#~%]")
CONN_ID = re.compile(r"^[a-z0-9][a-z0-9._-]*@[a-z0-9][a-z0-9._-]*$")
NAME = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
TEMPLATE_NAME = re.compile(r"^[a-z][a-z0-9_.-]*$")
ATTEMPT = re.compile(r"^[0-9a-f]{16}$")
MANAGE = {"disable": "direct", "rename": "direct", "enable": "terminal", "sign-in": "terminal",
          "remove": "terminal"}
CONNECT_KEYS = {"github": {"service", "id"}, "jira": {"service", "id"}, "m365": {"service", "id"},
                "stdio": {"service", "id", "runner", "package"}, "template": {"service", "id", "template"},
                "url": {"service", "id", "url"},                 # P4: an MCP server by its address (lotr onboard --url)
                "import": {"service", "zone", "servers"}}        # P4b: Claude Code's MCP servers (lotr setup-all)
# P4 (wizard-ux-spec A2, L2-url): the address the person pastes. https only; no user name or password, no ?query
# and no #fragment (a key never rides in an address); a host that is plainly private is refused here and lotr's
# own NetPolicy refuses the rest when onboard resolves it (--allow-private is never offered).
URL_MAX = 300
URL_PATH = re.compile(r"^[A-Za-z0-9._~/%-]*$")
HOST_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
PRIVATE_SUFFIXES = (".localhost", ".local", ".internal", ".intranet", ".lan", ".home", ".home.arpa", ".corp")
ONBOARD_NAME_MAX = 40          # lotrlib.onboard_flow._NAME
ONBOARD_RESERVED = ("discover", "agent", "compare", "tune")
PRIVATE_WORDS = "That address is a private network address. The page connects only to public https servers."
# P4b: one import is at most this many servers; ids are pull's (slug@zone)
MAX_IMPORT = 20
IMPORT_ARGS = ["setup-all", "--no-probe", "--no-desktop"]      # the read-only plan: Claude Code's files only
SUMMARY_MAX = 140              # gt_ui's REASON_MAX is 150; the reason adds nothing to the summary but the hash
PLAN_TIMEOUT = 25
SET_TIMEOUT = 20
TEST_TIMEOUT = 30
TEST_GAP = 10                  # seconds between two checks of one connection
# Wizard design v2, section 3: asking a server happens before the Touch ID, so it is limited
PROBE_GAP = 30                 # seconds between two probes of one host
PROBE_WINDOW, PROBE_MAX = 600, 10             # and at most this many probes, across hosts, in this many seconds
PLAN_KEEP = 120                # a plan is kept as long as a prepared change lives (gt_ui.CHANGE_TTL)
SCHEMES = ("oauth", "bearer", "none", "sse")  # the SCHEME half of `--expect ARCHETYPE:SCHEME`
CHALLENGES = ("bearer", "unstated")
FILE_CHANGED = "The setup file changed while gt was reading it, so nothing was prepared. Press the button again."
NO_PLAN = "LOTR could not say what it would do with that address; press the button again."
UNSTATED_KEY = ("This server did not say how it takes a key; it may need a named header, which LOTR cannot send "
                "yet.")
ABANDON_AFTER = 30 * 60        # an attempt with no exit marker after this long is "not finished"
KEEP_ATTEMPTS = 20
KEEP_DAYS = 7
MAX_RESULT = 64 * 1024
WIZ_REL = (".claude", "golden-thread", "ui", "lotr-wizard")
BAD = "the page sent something this step does not take; reload the page"


class Refused(Exception):
    def __init__(self, status, error, **extra):
        super().__init__(error)
        self.status, self.error, self.extra = status, error, extra


# ------------------------------------------------------------------------------------------------ helpers
def _page():
    import lotr_ui_page
    return lotr_ui_page


def _txt(value, cap=300):
    return _page()._txt(value, cap)


def _clean(value, cap=300):
    """Text from lotr's result file for the page: URLs and references made neutral words (as the page does),
    and any word shaped like a key or token hidden. lotr's Report never holds a value; this is the second
    line, before gt_ui's own scrub."""
    from lotrlib.secretcheck import looks_like_secret
    words = str(value if value is not None else "").split(" ")
    return _txt(" ".join("[hidden]" if looks_like_secret("text", w.strip(".,;:()")) else w for w in words), cap)


def _key_shaped(*values):
    """A known key or token format, a bearer value, a key block or a reference. Not the entropy rule: a docker
    digest or a pinned package looks random by design, and the shape checks below refuse anything else."""
    from lotrlib.secretcheck import looks_like_secret
    for v in values:
        why = looks_like_secret("text", v) if isinstance(v, str) else None
        if why and "random-looking" not in why:
            return True
    return False


def canon_sha(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode("utf-8")).hexdigest()


def file_sha(path):
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def wizard_dir(home=None):
    return Path(home or Path.home()).joinpath(*WIZ_REL)


def ensure_dir(d):
    d.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(d, 0o700)
    return d


def _write_private(path, text, mode=0o600):
    """Write a new file only (never through an existing name or a link), with `mode` from the start."""
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), mode)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    if os.name != "nt":
        os.chmod(path, mode)


def unlock_state():
    """'on' | 'off' | 'locked' | 'unknown', read the way the LOTR page reads it."""
    try:
        return _page().protection([])["unlock"]
    except Exception:                                          # noqa: BLE001 -- unreadable is unknown
        return "unknown"


def find_gateway(zone):
    """-> (home, gateway.json dict) for the gateway of `zone`, or raise. Only the homes the page shows."""
    page = _page()
    for h in page.gateway_homes():
        cfg = page._read_json(h / "gateway.json") or {}
        if (cfg.get("zone") or h.name) == zone:
            if cfg.get("mode") == "client":
                raise Refused(400, "this machine uses a hub; connections are added on the hub")
            return h, cfg
    have = [(page._read_json(h / "gateway.json") or {}).get("zone") or h.name for h in page.gateway_homes()]
    if not have:
        raise Refused(400, "LOTR is not set up on this machine")
    raise Refused(400, "this gateway is for %s accounts" % " and ".join(sorted(have)))


def load_registry(home):
    from lotrlib.registry import Registry
    try:
        return Registry.load(home / "registry.json")
    except Exception as exc:                                   # noqa: BLE001
        raise Refused(400, "LOTR's list of connections could not be read (%s)" % type(exc).__name__)


def _env():
    env = {"HOME": str(Path.home()), "PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"}
    # the switches that only take something away (no dialog, no browser, no daemon start) pass through too
    for k in ("LANG", "LOTR_STORE_DIR", "USERPROFILE", "SYSTEMROOT", "TEMP", "TMP", "GT_LOTR_NO_BROWSER",
              "GT_UNLOCK_NO_UI", "GT_UNLOCK_NO_START", "GT_INTEGRITY_NO_TTY"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


def run_lotr(home, args, timeout):
    """-> (exit code, parsed JSON or None). No shell, a clean environment, stdin closed."""
    try:
        p = subprocess.run([sys.executable, "-B", str(LOTR_PY), "--json", "--home", str(home)] + list(args),
                           env=_env(), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout,
                           cwd=str(HERE))
    except subprocess.TimeoutExpired:
        return None, {"error": {"code": "timeout"}}
    except (OSError, subprocess.SubprocessError) as exc:
        return None, {"error": {"code": type(exc).__name__}}
    try:
        out = json.loads(p.stdout) if p.stdout.strip() else None
    except ValueError:
        out = None
    return p.returncode, out if isinstance(out, dict) else None


def _err_code(out):
    err = (out or {}).get("error")
    from lotrlib.redact import safe_code
    return safe_code(err.get("code") if isinstance(err, dict) else err) if err else ""


def lotr_line(home, args):
    """The one command line for a terminal of the person's own (the "command" route)."""
    py = "python" if os.name == "nt" else "python3"
    return " ".join(shlex.quote(str(x)) for x in [py, LOTR_PY, "--home", home] + list(args))


def short_line(args):
    """`lotr setup github --id github@personal`: what the page says the terminal runs."""
    return " ".join(["lotr"] + [shlex.quote(str(a)) for a in args])


# ----------------------------------------------------------------------------------------- payload checks
def check_url(url):
    """-> (url, host) for an address the wizard may hand to `lotr onboard --url`, or a 400 in plain words. The
    address itself is never echoed (it may hold something the person did not mean to send)."""
    import urllib.parse
    if not isinstance(url, str) or not 12 <= len(url) <= URL_MAX or re.search(r"[\s\x00-\x1f\x7f\"'`\\<>^{}|]", url):
        raise Refused(400, "paste the whole address, like https://mcp.example.com/mcp")
    low = url.lower()
    if low.startswith("http://"):
        raise Refused(400, "the address must start with https://; plain http is not used")
    if not low.startswith("https://"):
        raise Refused(400, "paste the whole address, starting with https://")
    if "#" in url:
        raise Refused(400, "paste the address without the part after #")
    if "?" in url:
        raise Refused(400, "paste the address without the part after ?; a key or a token never goes in an address")
    try:
        p = urllib.parse.urlsplit(url)
        p.port                                                  # noqa: B018 -- ValueError on a bad port
    except ValueError:
        raise Refused(400, "that is not an address LOTR can use")
    if "@" in p.netloc or p.username or p.password:
        raise Refused(400, "the address must not carry a user name or password")
    from lotrlib import shaping
    if _key_shaped(*(p.path.split("/") + (p.hostname or "").split("."))) or shaping.scan_credentials(url):
        raise Refused(400, "that looks like a key; a key is never typed on this page, only in the Terminal")
    host = (p.hostname or "").rstrip(".")
    from lotrlib import oauth
    from lotrlib.errors import GatewayError
    try:
        oauth.NetPolicy().check_literal_host(url, "address")   # loopback, private, link-local, odd spellings
    except GatewayError:
        raise Refused(400, PRIVATE_WORDS)
    if not host or host == "localhost" or host.endswith(PRIVATE_SUFFIXES) or "." not in host:
        raise Refused(400, PRIVATE_WORDS)
    if len(host) > 253 or not all(HOST_LABEL.match(x) for x in host.split(".")) or not URL_PATH.match(p.path):
        raise Refused(400, "the address has characters LOTR does not take here")
    return url, host


def check_import(payload):
    """P4b: {"service": "import", "zone", "servers": "id1 id2 ..."} -> checked parts. The ids are pull's
    (slug@zone), all in the one zone, no repeats."""
    zone = payload["zone"]
    if zone not in ("personal", "work") and not NAME.match(zone):
        raise Refused(400, BAD)
    ids = payload["servers"].split(" ")
    if not payload["servers"] or len(payload["servers"]) > 2400 or len(ids) > MAX_IMPORT or \
            len(set(ids)) != len(ids):
        raise Refused(400, "choose from 1 to %d servers" % MAX_IMPORT)
    for i in ids:
        if not CONN_ID.match(i) or len(i) > 100 or ".." in i or i.split("@", 1)[1] != zone:
            raise Refused(400, BAD)
    return {"service": "import", "id": "import@" + zone, "name": "import", "zone": zone, "servers": ids}


def check_connect(payload):
    """-> dict of checked parts. Exact key sets; the first failure is a 400."""
    if not isinstance(payload, dict) or not isinstance(payload.get("service"), str):
        raise Refused(400, BAD)
    svc = payload["service"]
    if svc not in CONNECT_KEYS or set(payload) != CONNECT_KEYS[svc] or \
            not all(isinstance(v, str) for v in payload.values()):
        raise Refused(400, BAD)
    if _key_shaped(*payload.values()):
        raise Refused(400, "that looks like a key; a key is never typed on this page, only in the Terminal")
    if svc == "import":
        return check_import(payload)
    cid = payload["id"]
    if not CONN_ID.match(cid) or len(cid) > 100 or ".." in cid:
        raise Refused(400, "the name must be lower-case letters, digits, dots and dashes, like github@personal")
    name, zone = cid.split("@", 1)
    if svc == "stdio":
        runner, pkg = payload["runner"], payload["package"]
        if runner not in RUNNERS:
            raise Refused(400, BAD)
        if not TEMPLATE_NAME.match(name):
            raise Refused(400, "a program's name starts with a letter")
        if not 3 <= len(pkg) <= 200 or UNSAFE.search(pkg) or not PACKAGE[runner].match(pkg):
            raise Refused(400, "give the package with an exact version, like name@1.2.3")
        return {"service": svc, "id": cid, "name": name, "zone": zone, "runner": runner, "package": pkg,
                "template": name}
    if svc == "url":
        if not TEMPLATE_NAME.match(name) or len(name) > ONBOARD_NAME_MAX or name in ONBOARD_RESERVED:
            raise Refused(400, "the name starts with a letter and has at most %d characters" % ONBOARD_NAME_MAX)
        url, host = check_url(payload["url"])
        return {"service": svc, "id": cid, "name": name, "zone": zone, "url": url, "host": host, "template": name}
    tpl = SERVICES.get(svc) or payload.get("template")
    if not isinstance(tpl, str) or not TEMPLATE_NAME.match(tpl) or len(tpl) > 60:
        raise Refused(400, BAD)
    return {"service": svc, "id": cid, "name": name, "zone": zone, "template": tpl}


def check_manage(payload):
    if not isinstance(payload, dict) or payload.get("action") not in MANAGE:
        raise Refused(400, BAD)
    want = {"action", "id", "label"} if payload["action"] == "rename" else {"action", "id"}
    if set(payload) != want or not all(isinstance(v, str) for v in payload.values()):
        raise Refused(400, BAD)
    cid = payload["id"]
    if not CONN_ID.match(cid) or len(cid) > 100:
        raise Refused(400, BAD)
    out = {"action": payload["action"], "id": cid, "zone": cid.split("@", 1)[1]}
    if payload["action"] == "rename":
        from lotrlib.registry import label_problem
        why = label_problem(payload["label"])
        if why:
            raise Refused(400, "not renamed: %s" % why)          # the label is never echoed
        out["label"] = payload["label"]
    return out


# ------------------------------------------------------------------------------------------------ prepare
def route_for(platform=None, unlock=None):
    """'terminal' on a Mac with gt unlock on (lotr then asks gt unlock's step-up, not a typed code, in a
    window a program opened: spec review A2); else 'command' (the page copies)."""
    platform = platform or sys.platform
    unlock = unlock or unlock_state()
    return "terminal" if platform == "darwin" and unlock == "on" else "command"


def connect_argv(c, base=None):
    """The argv after `lotr.py --home HOME`, from the fixed table (spec 5.1). `base` is prepare's, and matters only
    for an address: a service LOTR knows, or an unfinished setup file, is set up by name; an address that was
    checked carries what the check saw (--expect); one that was not (a guide) is onboard's own."""
    if c["service"] == "import":
        # setup-all asks its own y/N at the Terminal and writes no result file: its exit code is the answer
        argv = ["setup-all", "--apply", "--no-desktop"]
        for i in c["servers"]:
            argv += ["--only", i]
        return argv
    if c["service"] == "stdio":
        return ["onboard", c["name"], "--package", " ".join(RUNNERS[c["runner"]] + [c["package"]])]
    if c["service"] == "url":
        base = base or {}
        if base.get("source"):
            return ["setup", base["template"], "--id", c["id"]]
        argv = ["onboard", c["name"], "--url", c["url"]]
        return argv + (["--expect", base["expect"]] if base.get("expect") else [])
    return ["setup", c["template"], "--id", c["id"]]


def manage_argv(m):
    a, cid = m["action"], m["id"]
    if a == "disable":
        return ["connection", "set", cid, "--enabled", "false"]
    if a == "enable":
        return ["connection", "set", cid, "--enabled", "true"]
    if a == "rename":
        return ["connection", "set", cid, "--label", m["label"]]
    if a == "sign-in":
        return ["login", cid]
    return ["disconnect", cid]


def _template(home, name):
    from lotrlib import conn_templates
    try:
        return conn_templates.get_template(home, name)
    except Exception:                                          # noqa: BLE001 -- unknown, or a bad file
        return None


def _has_setup_file(home, name):
    """A setup file of this name, readable or not: onboard would not write over it."""
    return _template(home, name) is not None or (Path(home) / "connections" / (name + ".json")).exists()


def _revision(home, template):
    """Which file `setup NAME` would read now, and which writing of it (its digest first); None when there is none."""
    tpl = _template(home, template)
    if tpl is None:
        return None
    source = tpl.get("source") or ""
    try:
        st = os.stat(source)
        return (file_sha(source), str(source), st.st_ino, st.st_mtime_ns, st.st_ctime_ns)
    except OSError:
        return None


def setup_lines(home, template, cid, runner):
    """-> (the setup file's SHA-256, the lines of `lotr setup NAME --id ID --plan`, read-only), or a refusal. The
    digest and the lines are of the same writing of the file: one written while it was planned is refused. No line
    is cut here: gt_ui shows each whole or prepares nothing."""
    before = _revision(home, template)
    if before is None:
        raise Refused(400, "the setup file for %s is not finished: LOTR has no setup file by that name" % template)
    # setup has a --json of its own, whose default would hide the top-level one: name it after the verb
    rc, plan = runner(home, ["setup", template, "--id", cid, "--plan", "--json"], PLAN_TIMEOUT)
    if _revision(home, template) != before:
        raise Refused(409, FILE_CHANGED)
    if not isinstance(plan, dict) or not plan.get("plan"):
        raise Refused(400, "LOTR could not say what setup would do (%s)" % (_err_code(plan) or "exit %s" % rc))
    if plan.get("status") == "template_not_ready":
        first = (plan.get("changes") or ["?"])[0]
        raise Refused(400, "the setup file for %s is not finished: %s" % (template, _txt(first, 200)))
    if plan.get("exists"):
        raise Refused(400, "%s is already connected" % cid)
    return before[0], [_txt(x, None) for x in plan.get("changes") or [] if isinstance(x, str)]


# ---------------------------------------------------------------------------- an address (wizard design v2, S8)
def _resolve(home, c):
    """What LOTR's own files already hold for this address. Reads files only; nothing is sent."""
    from lotrlib import onboard_flow
    try:
        return onboard_flow.resolve(home, c["name"], c["url"])
    except Exception as exc:                                   # noqa: BLE001 -- unreadable: ask nothing
        raise Refused(400, "LOTR could not read its setup files (%s)" % type(exc).__name__)


def _expect_ok(text):
    from lotrlib import onboard_flow
    if not isinstance(text, str):
        return False
    kind, _sep, scheme = text.partition(":")
    return kind in onboard_flow._SERVER_KINDS and scheme in SCHEMES


def _is_time(v):
    # bounded, so that nothing in a damaged file (NaN, infinity, a huge number) reaches the arithmetic
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < 1e12


def _kept_ok(v):
    return (isinstance(v, dict) and _is_time(v.get("at")) and _expect_ok(v.get("expect"))
            and v.get("challenge") in (None,) + CHALLENGES and isinstance(v.get("changes"), list)
            and bool(v["changes"]) and all(isinstance(x, str) for x in v["changes"]))


def _probe_store(change):
    """`change(store)` on probe-stamps.json, under one exclusive lock held across read, check and write, so two
    presses at once cannot both pass the limit. store = {"probes": [[host, time]], "plans": {key: kept plan}}.
    A change that raises writes nothing; what is damaged in the file is dropped."""
    from lotrlib import endpoint_health
    d = ensure_dir(wizard_dir())
    path = d / "probe-stamps.json"
    # the lock endpoint_health takes around its own read-modify-write (design v2 S7 gives it a name of its own)
    with endpoint_health._locked(d):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
        raw = raw if isinstance(raw, dict) else {}
        probes, plans = raw.get("probes"), raw.get("plans")
        store = {"probes": [p for p in probes if isinstance(p, list) and len(p) == 2 and isinstance(p[0], str)
                            and _is_time(p[1])] if isinstance(probes, list) else [],
                 "plans": {k: v for k, v in plans.items() if _kept_ok(v)} if isinstance(plans, dict) else {}}
        out = change(store)
        tmp = d / ("probe-stamps.%s.tmp" % secrets.token_hex(4))
        _write_private(tmp, json.dumps(store, sort_keys=True))
        os.replace(str(tmp), str(path))
    return out


def _probe_stamp(host, now):
    """Record a probe of `host` BEFORE it is made, or 429."""
    def change(store):
        recent = [p for p in store["probes"] if abs(now - p[1]) < PROBE_WINDOW]
        same = [t for h, t in recent if h == host and abs(now - t) < PROBE_GAP]
        wait = 0
        if same:
            wait = PROBE_GAP - (now - max(same))
        elif len(recent) >= PROBE_MAX:
            wait = PROBE_WINDOW - (now - min(t for _h, t in recent))
        if wait > 0:
            n = int(math.ceil(wait))
            raise Refused(429, "gt asked that server a moment ago; wait %d seconds." % n, retry_in=n)
        store["probes"] = recent + [[host, now]]
    _probe_store(change)


def _plan_key(cid, stored):
    """The kept plan's key: the connection id and the address as a setup file would store it, hashed."""
    return canon_sha([cid, stored])


def _read_plan(rc, out):
    """`onboard --plan`'s answer -> {"changes", "expect", "challenge"}, or a 400 in one sentence of the fixed
    table. Only a plan that produced a card is returned (so only that is ever kept)."""
    from lotrlib import onboard_flow
    words = onboard_flow.PHRASES
    if not isinstance(out, dict) or out.get("plan") is not True:
        raise Refused(400, "LOTR could not check that server (%s)" % (_err_code(out) or "exit %s" % rc))
    status, reason = out.get("status"), out.get("reason")
    if status == "unsupported" and isinstance(reason, str) and reason in onboard_flow.UNSUPPORTED:
        raise Refused(400, onboard_flow.UNSUPPORTED[reason])
    if status == "unreachable":
        raise Refused(400, words["unreachable"])
    if status == "refused":
        raise Refused(400, words["private"] if out.get("card") == [words["private"]] else words["refused"])
    card, lines = out.get("card"), out.get("changes")
    card = [x for x in card if isinstance(x, str)] if isinstance(card, list) else []
    expect = "%s:%s" % (out.get("archetype"), out.get("scheme"))
    if status != "ok" or out.get("source") is not None or not card or not _expect_ok(expect):
        raise Refused(400, NO_PLAN)
    lines = card + [x for x in (lines if isinstance(lines, list) else []) if isinstance(x, str)]
    challenge = out.get("challenge")
    return {"changes": [_txt(x, None) for x in lines], "expect": expect,
            "challenge": challenge if challenge in CHALLENGES else None}


def _address_plan(home, c, stored, runner, now):
    """What an unknown server would need: the kept plan, else one probe, stamped first."""
    key = _plan_key(c["id"], stored)
    kept = _probe_store(lambda store: store["plans"].get(key))
    if kept and abs(now - kept["at"]) < PLAN_KEEP:
        return kept
    _probe_stamp(c["host"], now)
    found = _read_plan(*runner(home, ["onboard", c["name"], "--url", c["url"], "--plan", "--json"], PLAN_TIMEOUT))

    def keep(store):
        store["plans"] = {k: v for k, v in store["plans"].items() if abs(now - v["at"]) < PLAN_KEEP}
        store["plans"][key] = dict(found, at=now)
    _probe_store(keep)
    return found


def _drop_plan(c):
    """Apply runs only after the Touch ID, so the next press of this address asks the server afresh."""
    from lotrlib import onboard_flow
    stored = onboard_flow._stored(c["url"])
    if stored is None or not (wizard_dir() / "probe-stamps.json").exists():
        return
    try:
        _probe_store(lambda store: store["plans"].pop(_plan_key(c["id"], stored), None))
    except OSError:                                            # the plan then ages out by itself
        pass


def prepare_address(home, c, base, runner, guided, now):
    """-> (summary, changes) for a connect by address; fills `base`. The order decides what is sent: LOTR's own
    files are read first, and only an address they say nothing about may be asked, and only for a press on the
    LOTR page (`guided` is exactly False)."""
    from lotrlib import onboard_flow
    found = _resolve(home, c)
    base.update(source=found["source"], template=found["template"], template_sha256=None, expect=None,
                challenge=None)
    if found["source"]:
        base["template_sha256"], lines = setup_lines(home, found["template"], c["id"], runner)
        if _resolve(home, c) != found:                         # the card's first words come from `found`
            raise Refused(409, FILE_CHANGED)
        summary = "connect %s from template %s" % (c["id"], found["template"])
        if len(summary) > SUMMARY_MAX:
            summary = "connect %s: a setup LOTR already has" % c["id"]
        return summary, [_txt(x, None) for x in onboard_flow.known_card(found)] + lines
    if _has_setup_file(home, c["name"]):                       # written for another address
        raise Refused(400, "LOTR already has a setup file named %s; choose another name" % c["name"])
    stored = onboard_flow._stored(c["url"])
    if stored is None:                                         # a cut address could read as another domain
        raise Refused(400, onboard_flow.PHRASES["refused"])
    summary = "connect %s: the MCP server at %s" % (c["id"], c["host"])
    if len(summary) > SUMMARY_MAX:
        summary = "connect %s: an MCP server by its address" % c["id"]
    if guided is not False:
        host = onboard_flow._card_host(c["host"]) or "that address"
        return summary, [
            "Nothing has been sent to %s yet. The Terminal run asks it how it signs in; no key, password or cookie "
            "is sent to ask." % host,
            "If it uses a key, the Terminal asks you to paste it: nothing shows while you paste, and it is kept for "
            "LOTR only. If it uses a browser sign-in, your browser opens the service's own page.",
            "LOTR writes a setup file named %s from what the server said, then adds %s and tests it."
            % (c["name"], c["id"])]
    plan = _address_plan(home, c, stored, runner, time.time() if now is None else now)
    base.update(expect=plan["expect"], challenge=plan["challenge"])
    return summary, list(plan["changes"])


def import_plan(home, runner):
    """-> {id: public plan row} from `lotr setup-all --no-probe --no-desktop` WITHOUT --apply: read-only, no
    server contacted, Claude Code's own files only."""
    rc, out = runner(home, list(IMPORT_ARGS), PLAN_TIMEOUT)
    rows = ((out or {}).get("plan") or {}).get("rows") if isinstance(out, dict) else None
    if not isinstance(out, dict) or not out.get("dry_run") or not isinstance(rows, list):
        raise Refused(400, "LOTR could not list Claude Code's MCP servers (%s)" % (_err_code(out) or "exit %s" % rc))
    return {r["id"]: r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)}


def import_rows(c, plan):
    """The plan rows of the chosen servers, in the order chosen; a server that is gone or would be skipped is
    refused in plain words (the page offers only the ones setup-all would add)."""
    rows = []
    for i in c["servers"]:
        r = plan.get(i)
        if r is None:
            raise Refused(400, "%s is no longer in Claude Code's list; reload the page" % i)
        if r.get("action") == "skip":
            raise Refused(400, "%s cannot be brought in from this page: %s" % (
                _clean(r.get("name") or i, 60), _clean(r.get("reason") or r.get("state") or "skipped", 160)))
        rows.append({k: r.get(k) for k in ("id", "name", "transport", "action", "creates")})
    return rows


def prepare_import(c, home, route, runner):
    rows = import_rows(c, import_plan(home, runner))
    base = {"id": c["id"], "home": str(home), "plan_sha256": canon_sha(rows)}
    argv = connect_argv(c)
    changes = ["%s: %s" % (_clean(r["name"], None), _clean(r["creates"], None)) for r in rows]
    changes.append("LOTR shows this list again in the Terminal and asks y/N before it changes anything. No key or "
                   "sign-in is copied from Claude Code.")
    n = len(rows)
    summary = "bring in %d MCP server%s from Claude Code to %s" % (n, "" if n == 1 else "s", c["zone"])
    if route == "terminal":
        changes.insert(0, "A Terminal window opens and runs: %s" % short_line(argv))
        return {"ok": True, "summary": summary, "changes": changes, "base": base, "route": "terminal"}
    changes.insert(0, "In a terminal of your own, run the command below.")
    return {"ok": True, "summary": summary, "changes": changes, "base": base, "route": "command",
            "commands": [lotr_line(home, argv)]}


def prepare_connect(payload, platform=None, unlock=None, runner=run_lotr, guided=None, now=None):
    c = check_connect(payload)
    home, _cfg = find_gateway(c["zone"])
    route = route_for(platform, unlock)
    if c["service"] == "import":
        return prepare_import(c, home, route, runner)
    reg = load_registry(home)
    if c["id"] in reg.connections:
        raise Refused(400, "%s is already connected" % c["id"])
    base = {"id": c["id"], "home": str(home)}
    if c["service"] == "url":
        summary, changes = prepare_address(home, c, base, runner, guided, now)
    elif c["service"] == "stdio":
        if _template(home, c["name"]) is not None:
            raise Refused(400, "LOTR already has a setup file named %s; choose another name" % c["name"])
        base["template_sha256"] = None
        changes = ["LOTR looks at the program's description without starting it, then shows the exact command "
                   "and asks: Run that program on this machine? Type y only if it is what you expect.",
                   "If the program needs a key, it tells you the one command that stores it (typed in the "
                   "terminal, not shown).",
                   "Then it adds %s and tests it." % c["id"]]
        summary = "connect %s: the program %s (%s)" % (c["id"], c["package"], c["runner"])
        if len(summary) > SUMMARY_MAX:
            summary = "connect %s: a program on this Mac (%s)" % (c["id"], c["runner"])
    else:
        base["template_sha256"], changes = setup_lines(home, c["template"], c["id"], runner)
        summary = "connect %s from template %s" % (c["id"], c["template"])
    argv = connect_argv(c, base)
    if route == "terminal":
        changes.insert(0, "A Terminal window opens and runs: %s" % short_line(argv))
        return {"ok": True, "summary": summary, "changes": changes, "base": base, "route": "terminal"}
    changes.insert(0, "In a terminal of your own, run the command below.")
    return {"ok": True, "summary": summary, "changes": changes, "base": base, "route": "command",
            "commands": [lotr_line(home, argv)]}


def prepare_manage(payload, platform=None, unlock=None):
    m = check_manage(payload)
    home, _cfg = find_gateway(m["zone"])
    reg = load_registry(home)
    conn = reg.connections.get(m["id"])
    if conn is None:
        raise Refused(400, "%s is not a connection on this gateway" % m["id"])
    enabled = conn.get("enabled", True) is not False
    oauth = (conn.get("auth") or {}).get("scheme") == "oauth"
    a, cid = m["action"], m["id"]
    if a == "disable" and not enabled:
        raise Refused(400, "%s is already turned off" % cid)
    if a == "enable" and enabled:
        raise Refused(400, "%s is already on" % cid)
    if a == "sign-in" and not oauth:
        raise Refused(400, "%s has no browser sign-in; it uses a key" % cid)
    base = {"id": cid, "home": str(home), "conn_sha256": canon_sha(conn)}
    how = MANAGE[a]
    argv = manage_argv(m)
    summary, changes = {
        "disable": ("turn off %s" % cid,
                    ["Claude can no longer use %s through LOTR. Nothing is deleted; Turn on brings it back." % cid]),
        "rename": ("rename %s on the page" % cid,
                   ["The page shows %s under the new name. Its id stays %s, so nothing that uses it changes."
                    % (cid, cid)]),
        "enable": ("turn on %s (in a Terminal)" % cid,
                   ["LOTR asks you to confirm it is you in that window, then Claude can use %s again." % cid]),
        "sign-in": ("sign in to %s again (in a Terminal)" % cid,
                    ["Your browser opens the service's sign-in page. It keeps the access it had."]),
        "remove": ("remove %s (in a Terminal)" % cid,
                   ["Removes %s from LOTR: the stored sign-in or key for it is deleted (and revoked at the service "
                    "where it supports that), and every enrolled machine loses it too." % cid]),
    }[a]
    if how == "direct":
        return {"ok": True, "summary": summary, "changes": changes, "base": base, "route": "direct"}
    route = route_for(platform, unlock)
    if route == "terminal":
        changes = ["A Terminal window opens and runs: %s" % short_line(argv)] + changes
        return {"ok": True, "summary": summary, "changes": changes, "base": base, "route": "terminal"}
    return {"ok": True, "summary": summary, "changes": ["In a terminal of your own, run the command below."] + changes,
            "base": base, "route": "command", "commands": [lotr_line(home, argv)]}


def prepare(kind, payload, platform=None, unlock=None, runner=run_lotr, guided=None, now=None):
    """`guided`: gt_ui's word on where the press came from; only an explicit False lets an address be asked."""
    if kind == "lotr-connect":
        return prepare_connect(payload, platform, unlock, runner, guided, now)
    if kind == "lotr-manage":
        return prepare_manage(payload, platform, unlock)
    raise Refused(400, BAD)


# -------------------------------------------------------------------------------------------------- apply
def _recheck_address(home, parts, base):
    """409 when what LOTR's files say about the address is no longer what prepare saw (nothing is sent)."""
    expect = base.get("expect")
    if expect is not None and not _expect_ok(expect):
        raise Refused(400, BAD)
    found = _resolve(home, parts)
    changed = (found["source"], found["template"]) != (base.get("source"), base.get("template"))
    if not changed and found["source"]:
        tpl = _template(home, found["template"])
        changed = tpl is None or file_sha(tpl.get("source") or "") != base.get("template_sha256")
    elif not changed:
        changed = _has_setup_file(home, parts["name"])
    if changed:
        raise Refused(409, "Confirmed, but LOTR's setup file for this address changed since this was prepared, so "
                           "nothing ran. Press the button again.")


def recheck(kind, parts, base, runner=run_lotr):
    """409 when the template or the registry changed since prepare (spec 5.4); for an import, when the plan of
    the chosen servers changed."""
    if not isinstance(base, dict) or base.get("id") != parts["id"]:
        raise Refused(400, BAD)
    home, _cfg = find_gateway(parts["zone"])
    if str(home) != base.get("home"):
        raise Refused(409, "Confirmed, but the gateway changed since this was prepared, so nothing ran. "
                           "Press the button again.")
    if kind == "lotr-connect" and parts["service"] == "import":
        try:
            rows = import_rows(parts, import_plan(home, runner))
        except Refused:
            rows = None
        if rows is None or canon_sha(rows) != base.get("plan_sha256"):
            raise Refused(409, "Confirmed, but Claude Code's list or LOTR's changed since this was prepared, so "
                               "nothing ran. Press the button again.")
        return home
    reg = load_registry(home)
    if kind == "lotr-connect":
        if parts["id"] in reg.connections:
            raise Refused(409, "Confirmed, but %s was connected since this was prepared, so nothing ran."
                          % parts["id"])
        if parts["service"] == "url":
            _recheck_address(home, parts, base)
        elif parts["service"] == "stdio":
            if _template(home, parts["name"]) is not None:
                raise Refused(409, "Confirmed, but a setup file named %s appeared since this was prepared, so "
                                   "nothing ran. Press the button again." % parts["name"])
        else:
            tpl = _template(home, parts["template"])
            if tpl is None or file_sha(tpl.get("source") or "") != base.get("template_sha256"):
                raise Refused(409, "Confirmed, but %s changed since this was prepared, so nothing ran. Press "
                                   "the button again." % parts["template"])
    else:
        conn = reg.connections.get(parts["id"])
        if conn is None or canon_sha(conn) != base.get("conn_sha256"):
            raise Refused(409, "Confirmed, but %s changed since this was prepared, so nothing ran. Press the "
                               "button again." % parts["id"])
    return home


# ---- the command journal (owner requirement 2026-11-14): every run from the page is journaled FIRST, through gt
# core's gt_exec_audit (begin -> audit_id; any failure = nothing runs). gt_ui finishes a Terminal run on its result.
JOURNAL_OFF = ("The command journal (gt core's gt_exec_audit) could not record this, so nothing was started: every "
               "run from this page is journaled first. Copy the command and run it yourself, or update gt.")
CLIENT_KEYS = ("token_id", "session_id", "origin", "host", "remote_addr")   # what gt_ui may pass; never a raw token


def _versions(d):
    """Version folders under `d`, newest first."""
    out = []
    try:
        for n in os.listdir(str(d)):
            if re.match(r"^\d+(\.\d+){1,3}$", n):
                out.append((tuple(int(x) for x in n.split(".")), n))
    except OSError:
        pass
    return [n for _v, n in sorted(out, reverse=True)]


def audit_candidates():
    """Where gt core's gt_exec_audit.py may be: the gt plugin beside gt-lotr (a source tree or the plugin cache),
    the gt plugin installed_plugins.json names, then gt's stable hooks folder."""
    root = HERE.parent.parent.parent
    cands = [root / name / v / "scripts" for name in ("golden-thread", "gt") for v in _versions(root / name)]
    try:
        reg = json.loads((Path.home() / ".claude" / "plugins" / "installed_plugins.json").read_text(encoding="utf-8"))
        for e in (reg.get("plugins", {}).get("gt@golden-thread-plugin") or []):
            if isinstance(e, dict) and e.get("installPath"):
                cands.append(Path(str(e["installPath"])) / "scripts")
    except (OSError, ValueError, AttributeError):
        pass
    try:
        from lotrlib import unlock as lu
        cands.append(Path(lu.hooks_dir()))
    except Exception:                                          # noqa: BLE001
        pass
    return cands


def audit_module():
    """gt core's gt_exec_audit, loaded by path (never a link), or None: then nothing runs."""
    import importlib.util
    for d in audit_candidates():
        f = d / "gt_exec_audit.py"
        if f.is_file() and not f.is_symlink():
            try:
                spec = importlib.util.spec_from_file_location("gt_exec_audit", str(f))
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
            except Exception:                                  # noqa: BLE001 -- a broken journal is no journal
                return None
    return None


def client_origin(client):
    """gt_exec_audit.begin's `origin`: what gt_ui saw of the request. Plain short strings only, nothing key-shaped;
    no `client` gives an origin of nulls."""
    out = {}
    if isinstance(client, dict):
        for k in CLIENT_KEYS:
            v = client.get(k)
            if isinstance(v, str) and 0 < len(v) <= 200 and not re.search(r"[\s;|&$<>`\"'\\(){}*?!#~%]", v) \
                    and not _key_shaped(v):
                out[k] = v
    return out


def journal_begin(argv, prompt, ref, client, audit=None, commands=()):
    """-> (module, audit_id), BEFORE anything runs. Refused (503) when the journal cannot record."""
    mod = audit if audit is not None else audit_module()
    if mod is None:
        raise Refused(503, JOURNAL_OFF, code="journal-unavailable", commands=list(commands))
    method = client.get("approval") if isinstance(client, dict) and client.get("approval") in ("touch-id", "confirm") \
        else "touch-id"
    try:
        aid = mod.begin("wizard", client_origin(client), "owner (LOTR page)", {"method": method, "approver": "owner"},
                        prompt, [str(w) for w in argv], str(Path.home()), ref=ref)
    except Exception:                                          # noqa: BLE001 -- AuditUnavailable or anything else
        raise Refused(503, JOURNAL_OFF, code="journal-unavailable", commands=list(commands))
    if not isinstance(aid, str) or not aid:
        raise Refused(503, JOURNAL_OFF, code="journal-unavailable", commands=list(commands))
    return mod, aid


def journal_finish(mod, aid, status, exit_code=None, detail=None):
    """-> None, or why the finish record was not written (the run already happened: this never raises)."""
    code = exit_code if isinstance(exit_code, int) and not isinstance(exit_code, bool) else None
    try:
        mod.finish(aid, status, exit_code=code, detail=detail)
        return None
    except Exception as exc:                                   # noqa: BLE001
        return "the command journal's finish record for %s was not written (%s)" % (aid, type(exc).__name__)


def prune(d, now=None, keep=KEEP_ATTEMPTS, days=KEEP_DAYS):
    """Keep the newest `keep` attempts, none older than `days` days; launchers are never left behind."""
    now = now or time.time()
    by = {}
    for f in d.iterdir() if d.is_dir() else []:
        m = re.match(r"^([0-9a-f]{16})\.", f.name)
        if m and not f.is_symlink():
            by.setdefault(m.group(1), []).append(f)
    def age(files):
        try:
            return min(f.stat().st_mtime for f in files)
        except OSError:
            return 0
    order = sorted(by, key=lambda a: age(by[a]), reverse=True)
    for i, a in enumerate(order):
        if i >= keep or now - age(by[a]) > days * 86400:
            for f in by[a]:
                try:
                    f.unlink()
                except OSError:
                    pass


def launcher_text(d, aid, argv, cwd, say):
    """The launcher: sh, umask 077, removes itself, runs the one argv, writes the exit code alone to A.done.
    Every word is quoted with shlex.quote; nothing from the page reaches it unquoted."""
    q = shlex.quote
    done = d / (aid + ".done")
    return "\n".join([
        "#!/bin/sh",
        "# gt_ui LOTR wizard, attempt %s: runs one lotr command, then writes its exit code. No transcript." % aid,
        "umask 077",
        "rm -f -- %s" % q(str(d / (aid + ".command"))),
        "cd -- %s || exit 1" % q(str(cwd)),
        "printf '%%s\\n\\n' %s" % q(say),
        " ".join(q(str(x)) for x in argv),
        "rc=$?",
        "printf '%%s\\n' \"$rc\" > %s && mv -f -- %s %s" % (q(str(done) + ".tmp"), q(str(done) + ".tmp"),
                                                            q(str(done))),
        "echo",
        "echo 'Finished. You can close this window and go back to the LOTR page.'",
        "exit \"$rc\"",
        "",
    ])


def terminal_app():
    return "iTerm" if os.path.isdir("/Applications/iTerm.app") else "Terminal"


def open_terminal(path):
    """-> True when the window was asked for. A FIXED argv: open -a APP FILE."""
    try:
        subprocess.Popen(["open", "-a", terminal_app(), str(path)], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False


def start_terminal(kind, parts, home, argv_tail, change_sha, what, opener=open_terminal, platform=None, client=None,
                   audit=None):
    """Journal the launch (begin, fail closed), write A.json and A.command, then open the Terminal on it."""
    if (platform or sys.platform) != "darwin":
        return {"ok": False, "state": "unavailable", "applied": False,
                "message": "On this computer, start it from a terminal.",
                "commands": [lotr_line(home, argv_tail)]}
    d = ensure_dir(wizard_dir())
    prune(d)
    aid = secrets.token_hex(8)
    result = d / (aid + ".result.json")
    with_result = kind == "lotr-connect" and parts.get("service") != "import"     # setup-all writes none
    plain_tail = list(argv_tail)
    if with_result:
        argv_tail = argv_tail + ["--result-file", str(result)]
    argv = [sys.executable, "-B", str(LOTR_PY), "--home", str(home)] + argv_tail
    mod, audit_id = journal_begin(argv, "%s %s (%s): %s; change %s" % (
        kind, parts["id"], parts.get("action") or parts.get("service") or "connect", what, change_sha[:16]),
        aid, client, audit, commands=[lotr_line(home, plain_tail)])
    rec = {"v": 1, "attempt": aid, "kind": kind, "action": parts.get("action") or "connect",
           "service": parts.get("service"), "template": parts.get("template"), "id": parts["id"],
           "zone": parts["zone"], "argv": argv, "change_sha256": change_sha, "created": int(time.time()),
           "audit_id": audit_id}
    if parts.get("challenge"):
        rec["challenge"] = parts["challenge"]                 # a refused key is then explained by it
    if kind == "lotr-connect" and (parts.get("known") or parts.get("service") not in ("stdio", "url", "import")):
        tpl = _template(home, parts["template"])
        rec["template_sha256"] = file_sha((tpl or {}).get("source") or "")
    try:
        _write_private(d / (aid + ".json"), json.dumps(rec, sort_keys=True) + "\n")
        launcher = d / (aid + ".command")
        _write_private(launcher, launcher_text(d, aid, argv, Path(home).parent, what), mode=0o700)
        opened = opener(launcher)
    except Exception as exc:                                   # noqa: BLE001 -- recorded, then the usual answer
        journal_finish(mod, audit_id, "failed", detail="the launch stopped (%s); nothing ran" % type(exc).__name__)
        raise
    if not opened:
        for f in (launcher, d / (aid + ".json")):
            try:
                f.unlink()
            except OSError:
                pass
        out = {"ok": False, "state": "unavailable", "applied": False, "audit_id": audit_id,
               "message": "A Terminal window could not be opened. Open one yourself and paste the command.",
               "commands": [lotr_line(home, plain_tail)]}
        lost = journal_finish(mod, audit_id, "failed", detail="the Terminal window could not be opened; nothing ran")
        if lost:
            out["journal"] = lost
        return out
    return {"ok": True, "state": "applied", "applied": True, "attempt": aid, "audit_id": audit_id,
            "message": "A Terminal window opened. Follow what it says there."}


def apply(kind, payload, base, change_sha, opener=open_terminal, platform=None, runner=run_lotr, client=None,
          audit=None):
    """`client`: what gt_ui saw of the request, for the journal only; `audit`: a stand-in for gt_exec_audit
    (tests), else gt core's, loaded by path."""
    if not (isinstance(change_sha, str) and re.match(r"^[0-9a-f]{64}$", change_sha)):
        raise Refused(400, BAD)
    if kind == "lotr-connect":
        parts = check_connect(payload)
        if parts["service"] == "url":
            _drop_plan(parts)
        home = recheck(kind, parts, base, runner)
        argv = connect_argv(parts, base)
        if parts["service"] == "url":
            if base.get("source"):                            # the record names the setup file that runs
                parts = dict(parts, template=base["template"], known=True)
            if base.get("challenge") in CHALLENGES:
                parts = dict(parts, challenge=base["challenge"])
        say = ("Bringing in Claude Code's MCP servers from the LOTR page." if parts["service"] == "import" else
               "Connecting %s from the LOTR page." % parts["id"])
        return start_terminal(kind, parts, home, argv, change_sha, say, opener, platform, client, audit)
    if kind != "lotr-manage":
        raise Refused(400, BAD)
    parts = check_manage(payload)
    home = recheck(kind, parts, base)
    argv = manage_argv(parts)
    if MANAGE[parts["action"]] == "terminal":
        say = {"enable": "Turning %s back on from the LOTR page.", "sign-in": "Signing %s in again from the LOTR page.",
               "remove": "Removing %s from the LOTR page."}[parts["action"]] % parts["id"]
        return start_terminal(kind, parts, home, argv, change_sha, say, opener, platform, client, audit)
    # direct: journaled here, begin before lotr runs and finish after (the argv run_lotr runs)
    mod, audit_id = journal_begin([sys.executable, "-B", str(LOTR_PY), "--json", "--home", str(home)] + argv,
                                  "%s %s (%s); change %s" % (kind, parts["id"], parts["action"], change_sha[:16]),
                                  change_sha, client, audit, commands=[lotr_line(home, argv)])
    try:
        rc, out = runner(home, argv, SET_TIMEOUT)
    except Exception as exc:                                   # noqa: BLE001 -- recorded, then the usual 500
        journal_finish(mod, audit_id, "failed", detail="lotr did not run (%s)" % type(exc).__name__)
        raise
    if rc != 0 or not isinstance(out, dict) or not out.get("ok"):
        why = _err_code(out) or "exit %s" % rc
        res = {"ok": False, "state": "failed", "applied": False, "audit_id": audit_id,
               "message": "LOTR did not make the change (%s)." % why}
        lost = journal_finish(mod, audit_id, "failed", rc, why)
    else:
        msg = ("Turned off: Claude cannot use it. Nothing was deleted." if parts["action"] == "disable" else
               "Renamed. The page shows the new name; the id is unchanged.")
        res = {"ok": True, "state": "applied", "applied": True, "message": msg, "audit_id": audit_id}
        lost = journal_finish(mod, audit_id, "ok", rc)
    if lost:
        res["journal"] = lost
    return res


# ------------------------------------------------------------------------------------------------ attempt
# The fixed table (spec section 9): a Report status, or for "failed" the step and the error code in its text,
# -> the reason shown and the fix offered. Nothing the result file says is shown except through it, or scrubbed.
REASONS = {
    "needs_credential": ("No key was pasted, so nothing was added.", "again", "Paste the key (Terminal)"),
    "needs_runtime": ("This program needs a tool that is not installed on this Mac.", "next",
                      "Copy the install line"),
    "needs_confirmation": ("You answered no, so the program was not added.", "again", "Start again"),
    "needs_terminal": ("The sign-in was not finished.", "again", "Sign in (Terminal)"),
    "needs_input": ("The setup needed an answer it did not get.", "again", "Start again"),
    "template_not_ready": ("The setup file for %(template)s is not finished.", "claude", "Ask Claude to help"),
}
AUTH_CODES = re.compile(r"\b(http_401|http_403|auth_failed|auth_invalid|insufficient_scope|secret_missing)\b")
HOST_CODES = re.compile(r"\btemplate_host_mismatch\b")
OAUTH_CODES = re.compile(r"\b(oauth_[a-z_]+|needs_login)\b")
REACH_CODES = re.compile(r"\b(unreachable|timeout|daemon_timeout|connect_failed|upstream_[a-z_]+|http_5\d\d|"
                         r"dns_[a-z_]+|tls_[a-z_]+)\b")


def secret_fix(home, template):
    """`lotr secret put NAME --force` for a template whose key is a store: reference, else None."""
    tpl = _template(home, template) if template else None
    ref = ((tpl or {}).get("connect") or {}).get("credential_ref") or ""
    if isinstance(ref, str) and ref.startswith("store:") and NAME.match(ref[6:]):
        return lotr_line(home, ["secret", "put", ref[6:], "--force"])
    return None


# P4: `lotr onboard --url` stops before setup with a status of its own (lotrlib.onboard_flow), kept by read_result
# as "onboard"; the wording is the spec's (wizard-ux-spec A2, Failures).
ONBOARD_STOPS = ("unreachable", "refused", "no_template_fits", "template_exists", "plan_changed", "unsupported")
PRIVATE_CODES = re.compile(r"(ssrf|private|loopback|link-local|metadata address)")
IMPORT_NOT_ALL = ("Not everything was brought in: you may have answered no, or a server needs a key or a sign-in "
                  "first. The Terminal window lists each one and the command for it.")


def explain_onboard(rec, result):
    stop = result.get("onboard")
    text = " ".join(str(s.get("text") or "") for s in result.get("steps") or [] if isinstance(s, dict))
    address = {"kind": "again", "label": "Check the address", "step": "url"}
    if stop in ("plan_changed", "unsupported"):
        from lotrlib import onboard_flow
        if stop == "plan_changed":
            return onboard_flow.PHRASES["plan_changed"], {"kind": "again", "label": "Check the server again"}
        name = result.get("reason")                            # read_result kept it only if it is in the table
        fix = {"kind": "claude", "label": "Ask Claude to help"} if name in (None, "not-mcp") else address
        return onboard_flow.UNSUPPORTED.get(name) or "LOTR cannot set up this server yet.", fix
    if stop == "unreachable":
        return "The server did not answer at that address.", address
    if stop == "no_template_fits":
        return ("LOTR could not tell how this server signs in; Claude can research a setup file.",
                {"kind": "claude", "label": "Ask Claude to help"})
    if stop == "refused" and PRIVATE_CODES.search(text):
        return PRIVATE_WORDS.split(". ", 1)[0] + ".", address
    if stop == "refused":
        return "LOTR would not use that address.", address
    return ("LOTR already has a setup file named %s; choose another name." % (rec.get("template") or "that"),
            {"kind": "again", "label": "Choose another name", "step": "name"})


def explain(rec, result, home):
    """-> (reason, fix) for a finished attempt that did not end in done. fix: {kind, label[, command]}."""
    if result.get("onboard") in ONBOARD_STOPS:
        return explain_onboard(rec, result)
    status = result.get("status")
    names = {"template": rec.get("template") or "it",
             "service": TITLES.get(rec.get("template")) or rec.get("template") or "The service"}
    if status in REASONS:
        reason, kind, label = REASONS[status]
        fix = {"kind": kind, "label": label}
        if kind == "next":
            nxt = [_clean(x, 300) for x in result.get("next") or [] if isinstance(x, str)]
            fix["lines"] = nxt[:3]
        return reason % names, fix
    text = " ".join(str(s.get("text") or "") for s in result.get("steps") or [] if isinstance(s, dict))
    step = next((s.get("step") for s in reversed(result.get("steps") or [])
                 if isinstance(s, dict) and s.get("mark") == "stop"), "") or ""
    if HOST_CODES.search(text):
        return ("The service asked to use an address the setup file does not name, so it was stopped.",
                {"kind": "claude", "label": "Ask Claude to help"})
    if AUTH_CODES.search(text):
        cmd = secret_fix(home, rec.get("template"))
        fix = {"kind": "copy", "label": "Paste a new key (Terminal)", "command": cmd} if cmd else \
            {"kind": "again", "label": "Start again"}
        reason = "%s did not accept the key." % names["service"]
        if rec.get("challenge") == "unstated":
            reason += " " + UNSTATED_KEY
        return reason, fix
    if OAUTH_CODES.search(text) or step == "sign-in":
        if rec.get("template") == "m365":
            return ("Microsoft did not allow the sign-in. Your IT admin may need to allow it.",
                    {"kind": "checklist", "label": "See the checklist again"})
        return "The sign-in was not finished.", {"kind": "again", "label": "Sign in (Terminal)"}
    if REACH_CODES.search(text):
        return ("%s did not answer. Check the network and try again." % names["service"],
                {"kind": "check", "label": "Check it again"})
    return ("It stopped at the %s step." % _txt(step or "last", 40)), {"kind": "again", "label": "Start again"}


def read_result(path):
    """-> the Report dict, scrubbed, or raise ValueError when it cannot be read safely."""
    st = os.lstat(str(path))
    import stat as _stat
    if not _stat.S_ISREG(st.st_mode) or st.st_size > MAX_RESULT:
        raise ValueError("not a plain file of a sane size")
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(d, dict):
        raise ValueError("not an object")
    from lotrlib.setup_run import STATUSES
    status = d.get("status") if d.get("status") in STATUSES else "failed"
    steps = []
    for s in (d.get("steps") or [])[:30]:
        if isinstance(s, dict):
            steps.append({"mark": _clean(s.get("mark"), 8), "step": _clean(s.get("step"), 40),
                          "text": _clean(s.get("text"), 400)})
    out = {"ok": status == "done", "status": status, "steps": steps,
           "next": [_clean(x, 300) for x in (d.get("next") or [])[:6] if isinstance(x, (str, int))]}
    if d.get("status") in ONBOARD_STOPS:
        out["onboard"] = d["status"]
        from lotrlib import onboard_flow
        if isinstance(d.get("reason"), str) and d["reason"] in onboard_flow.UNSUPPORTED:
            out["reason"] = d["reason"]                       # one of five names, never the server's words
    return out


def attempt(aid, now=None):
    if not isinstance(aid, str) or not ATTEMPT.match(aid):
        raise Refused(400, BAD)
    d = wizard_dir()
    try:
        rec = json.loads((d / (aid + ".json")).read_text(encoding="utf-8"))
        if not isinstance(rec, dict) or rec.get("attempt") != aid:
            raise ValueError
    except (OSError, ValueError):
        raise Refused(404, "no such attempt")
    now = now or time.time()
    age = max(0, int(now - int(rec.get("created") or 0)))
    out = {"ok": True, "attempt": aid, "id": _txt(rec.get("id"), 100), "kind": rec.get("kind"),
           "action": rec.get("action"), "service": rec.get("service"), "age_s": age}
    done = d / (aid + ".done")
    try:
        code = int((done.read_text(encoding="utf-8").strip() or "x")[:4])
    except (OSError, ValueError):
        code = None
    resf = d / (aid + ".result.json")
    result = None
    if resf.exists():
        try:
            result = read_result(resf)
        except Exception:                                      # noqa: BLE001
            result = {"unreadable": True}
    if code is None and not (isinstance(result, dict) and "status" in result):
        if age >= ABANDON_AFTER:
            out.update(state="not_finished", step="This setup was not finished.",
                       fix={"kind": "again", "label": "Start again"})
        else:
            out.update(state="waiting", step="Waiting for you in the Terminal window.")
        return out
    out["exit"] = code
    home = None
    try:
        home, _ = find_gateway(rec.get("zone"))
    except Refused:
        pass
    if isinstance(result, dict) and result.get("unreadable"):
        out.update(state="finished", ok=False, step="finished",
                   reason="The result could not be read safely, so it is not shown.",
                   fix={"kind": "check", "label": "Check it again"})
        return out
    if result is None:                         # a manage action writes no Report: its exit code is the answer
        if code == 0:
            out.update(state="finished", step="finished", result={"ok": True, "status": "done", "steps": []})
        elif rec.get("service") == "import":   # setup-all writes none either; its window says what happened
            out.update(state="finished", ok=False, step="finished", reason=IMPORT_NOT_ALL,
                       result={"ok": False, "status": "failed", "steps": []},
                       fix={"kind": "again", "label": "Start again"})
        else:
            out.update(state="not_finished", step="This was not finished.",
                       fix={"kind": "again", "label": "Start again"})
        return out
    out.update(state="finished", step="finished", result=result)
    if not result["ok"]:
        out["ok"] = False
        out["reason"], out["fix"] = explain(rec, result, home)
    return out


def open_attempts(home=None, now=None, limit=5):
    """The newest attempts with no exit marker yet (for the page's data block), read-only."""
    d = wizard_dir(home)
    now = now or time.time()
    out = []
    try:
        files = sorted(d.glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
    except OSError:
        return out
    for f in files:
        aid = f.name[:-5]
        if not ATTEMPT.match(aid) or (d / (aid + ".done")).exists():
            continue
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        age = max(0, int(now - int(rec.get("created") or 0))) if isinstance(rec, dict) else 0
        if age >= ABANDON_AFTER:
            continue
        out.append({"attempt": aid, "id": _txt(rec.get("id"), 100), "kind": rec.get("kind"),
                    "action": rec.get("action"), "service": rec.get("service") if rec.get("service") in
                    CONNECT_KEYS else None, "state": "waiting", "age_s": age})
        if len(out) >= limit:
            break
    return out


# --------------------------------------------------------------------------------------------------- test
DOOR_CODES = re.compile(r"(door|unlock|not_allowed|forbidden|subject|catalog_scope|refused)")


def _stamp(cid, now):
    """One check per connection per TEST_GAP seconds, across processes: a small file in the wizard folder."""
    d = ensure_dir(wizard_dir())
    path = d / "test-stamps.json"
    try:
        stamps = json.loads(path.read_text(encoding="utf-8"))
        stamps = stamps if isinstance(stamps, dict) else {}
    except (OSError, ValueError):
        stamps = {}
    last = stamps.get(cid)
    if isinstance(last, (int, float)) and 0 <= now - last < TEST_GAP:
        raise Refused(429, "It was checked a moment ago; wait a few seconds.",
                      retry_in=int(TEST_GAP - (now - last)) + 1)
    stamps = {k: v for k, v in stamps.items() if isinstance(v, (int, float)) and now - v < 3600}
    stamps[cid] = now
    tmp = d / ("test-stamps.%s.tmp" % secrets.token_hex(4))
    _write_private(tmp, json.dumps(stamps))
    os.replace(str(tmp), str(path))


def test(cid, now=None, runner=run_lotr):
    if not isinstance(cid, str) or not CONN_ID.match(cid) or len(cid) > 100:
        raise Refused(400, BAD)
    page = _page()
    home, cfg = find_gateway(cid.split("@", 1)[1])
    reg = load_registry(home)
    conn = reg.connections.get(cid)
    if conn is None:
        raise Refused(404, "%s is not a connection on this gateway" % cid)
    now = now or time.time()
    _stamp(cid, now)
    counts, _names, _note = page.rate_ops(conn)
    out = {"ok": True, "id": cid, "checked_at": time.strftime("%Y-%m-%d %H:%M", time.localtime(now)),
           "ops": counts}
    if conn.get("enabled", True) is False:
        out.update(state="disabled", word=page.STATE_WORD["disabled"], plain=page.plain_state("disabled", {}, {}, ""))
        return out
    rc, st = runner(home, ["status", "--check", "--connection", cid], TEST_TIMEOUT)
    code = _err_code(st)
    if rc != 0 or not isinstance(st, dict) or code:
        if code in ("daemon_unreachable", "no_front_door"):
            out.update(state="unknown", word="unknown", plain="The LOTR gateway is not running.",
                       fix={"kind": "start-gateway", "label": "Start the gateway"})
        elif code and DOOR_CODES.search(code):
            out.update(state="not_checked", word="information",
                       plain="This page cannot ask LOTR directly while gt unlock limits it to Claude's MCP door; "
                             "the Terminal's test is the one that counts.")
        else:
            out.update(state="unknown", word="unknown",
                       plain="LOTR could not check it (%s)." % (code or "exit %s" % rc))
        return out
    row = next((r for r in st.get("connections") or [] if isinstance(r, dict) and r.get("id") == cid), {})
    state = row.get("state") if row.get("state") in page.STATES else "unknown"
    out.update(state=state, word=page.STATE_WORD.get(state, "unknown"),
               plain=page.plain_state(state, row, {"running": True}, cfg.get("mode") or "local"))
    if state == "error":
        out["fix"] = {"kind": "check", "label": "Check it again"}
    elif state == "needs sign-in":
        out["fix"] = {"kind": "sign-in", "label": "Sign in again"}
    return out


# ---------------------------------------------------------------------------------------------------- CLI
# ------------------------------------------------------------------------------------------------ form sources
# gt 0.23.0, design 27 D10 F2: the LOTR rows of gt_form's closed source table. Read-only: the registry files, the
# page's own template and import plans (probe off), and D8 W1's `lotr ops` (a read through the daemon).
SOURCE_NAMES = ("lotr.zones", "lotr.connections", "lotr.ops", "lotr.services", "lotr.templates", "lotr.imports")
SOURCE_ARGS = {"lotr.zones": (), "lotr.connections": ("zone", "tier"), "lotr.ops": ("zone", "connection", "tier"),
               "lotr.services": (), "lotr.templates": ("zone",), "lotr.imports": ("zone",)}
SOURCE_ZONE = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")
SOURCE_TIERS = ("read", "write", "consent")
SOURCE_ITEMS = 500
OPS_TIMEOUT = 30
NO_OPS = "your LOTR cannot list an op's arguments yet; type the op's name instead"


def _source_args(name, raw):
    try:
        args = json.loads(raw) if isinstance(raw, str) and len(raw) <= 4096 else None
    except ValueError:
        args = None
    if not isinstance(args, dict) or any(k not in SOURCE_ARGS[name] for k in args):
        raise Refused(400, "that source does not take those arguments")
    z = args.get("zone")
    if z is not None and not (isinstance(z, str) and SOURCE_ZONE.fullmatch(z)):
        raise Refused(400, "that is not a zone name")
    t = args.get("tier")
    if t is not None and t not in SOURCE_TIERS:
        raise Refused(400, "that is not a tier")
    c = args.get("connection")
    if name == "lotr.ops" and not (isinstance(c, str) and CONN_ID.fullmatch(c)):
        raise Refused(400, "that is not a connection id")          # R1: checked before it reaches any argv
    return args


def _source_home(zone):
    """-> (home, zone) of the gateway for `zone`, or of the first gateway the page shows."""
    if zone:
        return find_gateway(zone)[0], zone
    for h in _page().gateway_homes():
        cfg = _page()._read_json(h / "gateway.json") or {}
        if cfg.get("mode") != "client":
            return h, cfg.get("zone") or h.name
    raise Refused(400, "LOTR is not set up on this machine")


def source(name, raw_args, runner=run_lotr):
    if name not in SOURCE_NAMES:
        raise Refused(400, "that is not a LOTR source")
    args = _source_args(name, raw_args)
    page, items = _page(), []
    try:
        if name == "lotr.zones":
            for h in page.gateway_homes():
                cfg = page._read_json(h / "gateway.json") or {}
                z = cfg.get("zone") or h.name
                items.append({"value": z, "label": z, "mode": cfg.get("mode"), "can": cfg.get("mode") != "client"})
        elif name == "lotr.services":
            for sid, _tpl, _n, title, what in page.WIZARD_SERVICES:
                items.append({"value": sid, "label": title, "what": what})
            items += [{"value": "url", "label": "Paste an address", "what": "an MCP server's URL."},
                      {"value": "stdio", "label": "A program on this computer", "what": "an MCP server that runs here."},
                      {"value": "template", "label": "Something else", "what": "any service LOTR has a setup file for."},
                      {"value": "import", "label": "Bring in the MCP servers Claude Code has",
                       "what": "each with LOTR's rules."}]
        elif name == "lotr.templates":
            home, _z = _source_home(args.get("zone"))
            for tpl in page.wizard_templates(home):
                items.append({"value": tpl["name"], "label": tpl["name"], "what": tpl.get("summary") or "",
                              "kind": tpl.get("kind"), "badge": tpl.get("badge")})
        elif name == "lotr.imports":
            home, _z = _source_home(args.get("zone"))
            for r in page.wizard_imports(home, load_registry(home))["rows"]:
                items.append({"value": r["id"], "label": r["name"], "kind": r["kind"], "can": r["can"],
                              "why": r["why"]})
        elif name == "lotr.connections":
            home, _z = _source_home(args.get("zone"))
            reg = load_registry(home)
            for cid in sorted(reg.connections)[:SOURCE_ITEMS]:
                conn = reg.connections[cid]
                counts = page.rate_ops(conn)[0]
                tiers = [t for t in SOURCE_TIERS if counts.get(t)]
                if args.get("tier") and args["tier"] not in tiers:
                    continue
                items.append({"value": cid, "label": conn.get("label") or conn.get("identity") or cid,
                              "service": conn.get("profile") or conn.get("kind"), "tiers": tiers,
                              "state": "disabled" if conn.get("enabled", True) is False else "enabled"})
        elif name == "lotr.ops":
            home, _z = _source_home(args.get("zone"))
            cid = args["connection"]
            if cid not in load_registry(home).connections:
                return {"ok": False, "state": "unavailable", "why": "this gateway has no connection by that id"}
            code, out = runner(home, ["ops", cid, "--all"], OPS_TIMEOUT)
            if not isinstance(out, dict) or out.get("ok") is False or not isinstance(out.get("ops"), list):
                err = _err_code(out) if isinstance(out, dict) else ""
                why = NO_OPS if code == 2 or err in ("usage", "unknown_command", "unknown_method") else \
                    "LOTR could not list that connection's operations%s" % (" (%s)" % err if err else "")
                return {"ok": False, "state": "unavailable", "why": why}
            for e in out["ops"][:SOURCE_ITEMS]:
                if not isinstance(e, dict) or not isinstance(e.get("op"), str):
                    continue
                if args.get("tier") and e.get("tier") != args["tier"]:
                    continue
                params = [{k: p.get(k) for k in ("name", "type", "required", "enum") if k in p}
                          for p in (e.get("params") or []) if isinstance(p, dict)]
                items.append({"value": e["op"], "label": e.get("summary") or e["op"], "tier": e.get("tier"),
                              "params": params})
    except Refused as r:
        return {"ok": False, "state": "unavailable", "why": r.error}
    return {"ok": True, "items": items[:SOURCE_ITEMS]}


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
                # an older gt_ui sends no `guided`, and then no server is asked
                if set(req) not in ({"kind", "payload"}, {"kind", "payload", "guided"}):
                    raise Refused(400, BAD)
                out = prepare(req["kind"], req["payload"], guided=req.get("guided"))
            else:
                # `client` (optional): what gt_ui saw of the request, for the command journal only
                if set(req) not in ({"kind", "payload", "base", "change_sha256"},
                                    {"kind", "payload", "base", "change_sha256", "client"}):
                    raise Refused(400, BAD)
                out = apply(req["kind"], req["payload"], req["base"], req["change_sha256"], client=req.get("client"))
        elif verb in ("attempt", "test") and len(argv) == 3 and argv[1] == "--id":
            out = attempt(argv[2]) if verb == "attempt" else test(argv[2])
        elif verb == "source" and len(argv) in (2, 3):
            out = source(argv[1], argv[2] if len(argv) == 3 else "{}")
        else:
            raise Refused(400, "usage: lotr_ui_wizard.py prepare|apply < JSON, or attempt|test --id ID")
    except Refused as r:
        out = dict(r.extra, ok=False, status=r.status, error=r.error)
    except Exception as exc:                                   # noqa: BLE001 -- never a traceback on the page
        out = {"ok": False, "status": 500, "error": "the wizard stopped (%s)" % type(exc).__name__}
    _answer(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
