#!/usr/bin/env python3
"""lotr_ui_page.py -- the data for gt_ui's LOTR page (gt-lotr 0.5.2, gt 0.23.0).

    python3 lotr_ui_page.py          # prints one JSON object; gt_ui runs it for /api/page/lotr

gt_ui finds the page through templates/ui/pages/lotr.json and serves this script's output through its own
credential scrub (U5). What it shows, for people who do not live in a terminal:

  * each LOTR gateway on this machine (normally one: ~/.config/gt-lotr/personal), its connections and whether
    each works -- the same rows `lotr status` prints, asked of the running daemon with check FALSE, so no
    connection is ever contacted; a stopped daemon makes every row "unknown", never a guess (gt_ui D1)
  * the enrolled machines (registry clients): name, machine, what each may reach, up to which tier
  * which operations of each connection are read, write, need a confirmation (consent) or are blocked, rated by
    the gateway's own rule (lotrlib.policy.classify over lotrlib.profiles), from registry.json alone
  * the gt unlock level that covers each tier (gt core's gt_unlock_policy, loaded the way lotrlib.unlock loads
    it), and, honestly, the MCP servers Claude Code talks to directly, which LOTR does not cover
  * actions, each ending in one of three routes: "setting" (a key gt_ui's presence gate may change), "claude"
    (a request saved to the inbox) or "command" (copy it, run it in a terminal). Adding or removing a
    connection and enrolling or revoking a machine change access: they are "claude" and "command" only, each
    with a plain-language summary of what changes
  * `wizard`: the data of the "Connect a service" wizard (the zones that have a gateway, with the command prefix
    for each; a set-up offer for a zone that has none; the services; the templates for "Something else"). The
    page builds one `lotr setup` / `lotr onboard` line from shape-checked choices for the person to copy. Once
    gt_ui wires the wizard's Change kinds (it says so with GT_UI_LOTR_WIZARD=1 in this script's environment),
    `route` is "terminal" on a Mac with gt unlock on: the page then starts that line in a Terminal after Touch ID
    (lotr_ui_wizard.py, the server side), and `open_attempts` lists the attempts still waiting. P4: `prereq`
    (set up, gateway running, gt unlock, each with its fix), `runtimes` (npx, uvx, docker on PATH; nothing is
    run) and `imports` (per gateway, what `lotr setup-all` without --apply would do with each MCP server Claude
    Code has: the same plan in-process, probe off, so no server is contacted)

READ-ONLY: it reads gateway.json, registry.json, Claude Code's MCP lists and gt unlock's policy, and sends the
daemon one `status` request. It writes nothing, starts nothing, resolves no credential and asks no hub (a hub
client would have to open its hub key to ask). No credential, credential reference or client-secret hash is
copied into the output: every row is built from named fields only. Whole run capped at TOTAL_TIMEOUT seconds.
"""
import json
import os
import sys
import threading
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

STATUS_TIMEOUT = 4.0        # the daemon's status answer (check false: no connection is contacted)
TOTAL_TIMEOUT = 20.0        # gt_ui gives a data script 30 s
MAX_GATEWAYS = 4
MAX_CONNECTIONS = 100
MAX_OPS_NAMED = 40
MAX_MACHINES = 100
MAX_OUTSIDE = 50
TIERS = ("read", "write", "consent", "deny")
STATES = ("connected", "needs sign-in", "error", "not used yet", "disabled")
# a connection's state -> gt_ui's state word (gt_ui.STATES) for its badge
STATE_WORD = {"connected": "operational", "needs sign-in": "needs attention", "error": "needs attention",
              "not used yet": "information", "disabled": "off", "unknown": "unknown"}
CLAUDE_REQUESTS = "ui_claude_requests"      # the one gt_ui CHANGE_SETTINGS key this page offers
LEVEL_WORDS = {
    "open": "No Touch ID needed.",
    "unlocked": "Needs gt unlock to be unlocked: one Touch ID opens a session for a while.",
    "step_up": "A fresh Touch ID every time.",
    "deny": "Always refused.",
    "off": "gt unlock is off, so this does not ask for Touch ID.",
    "locked": "gt unlock's policy has a problem, so this is refused until the policy is fixed (no Touch ID can open it).",
    "unknown": "gt unlock could not be read here, so this page cannot say which check applies (no Touch ID is assumed).",
}
PROTECTED = (
    ("read", "lotr:*:read", "Reading", "Looking things up: lists, searches, a single item."),
    ("write", "lotr:*:write", "Writing", "Changing something: a comment, a new issue, an edit."),
    ("consent", "lotr:*:consent", "Needs your confirmation",
     "Things that are hard to undo: sending mail, merging, deleting."),
    ("enroll", "gt:hub:enroll", "Enrolling or revoking a machine", "Giving another machine access, or taking it away."),
    ("disconnect", "gt:lotr:disconnect", "Removing a connection", "Deleting a connection and its stored sign-in."),
)


def _txt(value, cap=300):
    """A string fit for the page: URLs and credential references made neutral words, cut to `cap`."""
    from lotrlib.redact import scrub_text
    return scrub_text(str(value if value is not None else ""))[:cap]


def _when(ts):
    return (ts[:10] + " " + ts[11:16]) if isinstance(ts, str) and len(ts) >= 16 else ""


def _read_json(path):
    try:
        with open(str(path), encoding="utf-8") as fh:
            v = json.load(fh)
        return v if isinstance(v, dict) else None
    except (OSError, ValueError):
        return None


def _q(s):
    return '"%s"' % str(s).replace('"', '\\"')


def lotr_cmd(home, *args):
    py = "python" if os.name == "nt" else "python3"
    return " ".join([py, _q(HERE / "lotr.py"), "--home", _q(home)] + list(args))


def action(kind, label, summary, routes, command=None, request=None, setting=None, changes_access=False):
    a = {"kind": kind, "label": label, "summary": summary, "routes": list(routes),
         "changes_access": bool(changes_access)}
    if command:
        a["command"] = command
    if request is not None:
        a["request"] = dict(request, action=kind)
    if setting is not None:
        a["setting"] = setting
    return a


# ------------------------------------------------------------------------------------------- the gateways
def gateway_homes():
    """LOTR homes on this machine: LOTR_HOME if set, then every ~/.config/gt-lotr/<zone> with a gateway.json
    (personal first)."""
    seen, out = set(), []
    env = os.environ.get("LOTR_HOME")
    cands = [Path(env).expanduser()] if env else []
    base = Path.home() / ".config" / "gt-lotr"
    try:
        zones = sorted((p for p in base.iterdir() if p.is_dir()), key=lambda p: (p.name != "personal", p.name))
    except OSError:
        zones = []
    for p in cands + zones:
        if (p / "gateway.json").is_file() and str(p) not in seen:
            seen.add(str(p))
            out.append(p)
    return out[:MAX_GATEWAYS]


def ask_status(home, mode):
    """-> (status dict or None, daemon info). Only `status` with check false: the daemon answers from what it
    already knows; no connection is contacted. A hub client is never asked (it would open its hub key)."""
    if mode == "client":
        hub = ((_read_json(home / "gateway.json") or {}).get("hub") or {}).get("url")
        return None, {"running": None, "message": _txt(
            "This machine reaches LOTR through a hub%s. Whether each connection works is known on the hub; "
            "this page does not ask it, because asking would use this machine's hub key. Run the check "
            "command below in a terminal to ask." % ((" at " + hub) if hub else ""))}
    from lotrlib.client import Client
    from lotrlib.errors import GatewayError
    from lotrlib.redact import safe_code
    try:
        st = Client.from_home(home, timeout=STATUS_TIMEOUT).request("status", {"check": False})
    except GatewayError as e:
        code = safe_code(e.code)
        if code in ("daemon_unreachable", "no_front_door"):
            msg = ("The LOTR gateway is not running, so nobody can use it right now and this page cannot "
                   "say whether each connection works.")
        elif code == "daemon_timeout":
            msg = "The LOTR gateway did not answer within %d seconds." % STATUS_TIMEOUT
        else:
            msg = "The LOTR gateway did not answer (%s)." % code
        return None, {"running": False, "message": msg, "code": code}
    except Exception as exc:                                   # noqa: BLE001 -- never a traceback on the page
        return None, {"running": False, "message": "The LOTR gateway could not be asked (%s)." % type(exc).__name__}
    if not isinstance(st, dict) or not st.get("ok"):
        return None, {"running": False, "message": "The LOTR gateway answered, but not with its status."}
    return st, {"running": True, "message": "The LOTR gateway is running."}


def rate_ops(conn):
    """-> ({tier: count}, {tier: [names]}, note). The gateway's own rating: profiles + policy.classify."""
    from lotrlib import policy, profiles
    counts = {t: 0 for t in TIERS}
    names = {t: [] for t in TIERS}
    try:
        ops = profiles.for_connection(conn)["ops"]
    except Exception:                                          # noqa: BLE001
        return counts, names, "LOTR does not know this connection's operations."
    for op in ops:
        try:
            tier = policy.classify(conn, op)
        except Exception:                                      # noqa: BLE001 -- unrated is the strictest
            tier = "consent"
        tier = tier if tier in TIERS else "consent"
        counts[tier] += 1
        if len(names[tier]) < MAX_OPS_NAMED:
            names[tier].append(_txt(op.get("name"), 80))
    note = ""
    if conn.get("kind") != "mcp":
        note = ("Calls not in this list can also be made by method and path: a GET is a read, anything else "
                "is a write, and the connection's own rules come first.")
    elif not ops:
        note = "LOTR has not listed this server's tools yet; it does when the gateway first talks to it."
    return counts, names, note


def plain_state(state, row, daemon, mode):
    if state == "connected":
        return "Works." + (" Last used successfully %s." % _when(row.get("last_ok")) if row.get("last_ok") else "")
    if state == "needs sign-in":
        return "Needs you to sign in again before Claude can use it."
    if state == "error":
        err = row.get("last_error") or {}
        from lotrlib.redact import safe_code
        return "Not working: the last try failed%s." % (
            " (%s, %s)" % (safe_code(err.get("code")), _when(err.get("at"))) if err else "")
    if state == "not used yet":
        return "Set up, but not used yet, so LOTR cannot say yet whether it works."
    if state == "disabled":
        return "Turned off: Claude cannot use it."
    if mode == "client":
        return "Unknown from this machine: the hub knows."
    return "Unknown: the gateway is not running, so it cannot say whether this works."


def connection_rows(home, reg, status, daemon, mode):
    by_id = {}
    for r in (status or {}).get("connections") or []:
        if isinstance(r, dict) and isinstance(r.get("id"), str):
            by_id[r["id"]] = r
    rows = []
    for cid in sorted(reg.connections)[:MAX_CONNECTIONS]:
        conn = reg.connections[cid]
        st = by_id.get(cid) or {}
        state = st.get("state") if status is not None and st.get("state") in STATES else "unknown"
        if conn.get("enabled", True) is False:
            state = "disabled"
        counts, names, note = rate_ops(conn)
        cred = st.get("credential")
        row = {"id": _txt(cid, 120), "name": _txt(conn.get("label") or conn.get("identity") or cid, 120),
               "description": _txt(conn.get("description") or "", 200),
               "kind": "MCP server" if conn.get("kind") == "mcp" else "web service",
               "state": state, "word": STATE_WORD.get(state, "unknown"),
               "plain": plain_state(state, st, daemon, mode),
               "last_ok": _when(st.get("last_ok")), "ops": counts, "op_names": names, "ops_note": note,
               "credential_stored": (bool(cred.get("present")) if isinstance(cred, dict)
                                     and isinstance(cred.get("present"), bool) else None)}
        if conn.get("locality") == "local":
            row["local"] = True
        # what the wizard's manage buttons may offer (gt 0.23.0, S4); the server checks again before any change
        row["manage"] = {"enabled": conn.get("enabled", True) is not False,
                         "oauth": (conn.get("auth") or {}).get("scheme") == "oauth"}
        acts = []
        if state == "needs sign-in":
            oauth = (conn.get("auth") or {}).get("scheme") == "oauth"
            if oauth:
                acts.append(action(
                    "sign-in", "Sign in again",
                    "Signs %s in again in your own terminal: the service's sign-in page opens in your browser. "
                    "It keeps the access it had (it can add, never remove, permissions)." % cid,
                    ["command"], command=lotr_cmd(home, "login", _q(cid))))
        if state == "error":
            acts.append(action("check-now", "Check it again",
                               "Asks %s once whether it answers, in your terminal, and shows the result. "
                               "Nothing is changed." % cid,
                               ["command"], command=lotr_cmd(home, "status", "--check", "--table")))
        acts.append(action(
            "remove-connection", "Remove this connection",
            "Removes %s from LOTR: Claude can no longer reach %s through LOTR, the stored sign-in or key for it "
            "is deleted (and revoked at the service where it supports that), and every enrolled machine loses "
            "it too. To use it again you add it again." % (cid, row["name"]),
            ["claude", "command"], command=lotr_cmd(home, "disconnect", _q(cid)),
            request={"target": cid}, changes_access=True))
        row["actions"] = acts
        row["agent_maker"] = agent_maker(cid, len(rows))
        rows.append(row)
    return rows


MAX_MAKER = 8                      # connections whose agent files are shown in full


def agent_maker(cid, n):
    """What the page's Agent maker tab shows for one connection: the agent files `lotr_agent_make.py make` would write
    (built from the registry and the gateway's own ratings, nothing contacted), whether each is already installed, and
    the two commands (see them; install them). Beyond MAX_MAKER connections only the commands are given."""
    cmd = " ".join(["python" if os.name == "nt" else "python3", _q(HERE / "lotr_agent_make.py"), "make", _q(cid)])
    out = {"show": cmd, "install": cmd + " --install", "files": [], "error": ""}
    if n >= MAX_MAKER:
        return out
    try:
        import lotr_agent_make as mk
        d = mk.describe(cid)
    except Exception as exc:                                   # noqa: BLE001 -- never a traceback on the page
        out["error"] = "The agent maker could not run (%s)." % type(exc).__name__
        return out
    if d.get("error"):
        out["error"] = _txt(d["error"], 200)
        return out
    out["ops"] = d["ops"]
    out["files"] = [{"name": k, "state": d["state"].get(k, "absent"), "lines": v[:12000].splitlines()} for k, v in sorted(d["files"].items())]
    return out


def machine_rows(home, reg):
    rows = []
    for mid in sorted(reg.clients)[:MAX_MACHINES]:
        c = reg.clients[mid]
        revoked = bool(c.get("revoked"))
        allow = [str(a)[:80] for a in (c.get("allow") or [])][:20]
        row = {"id": _txt(mid, 80), "machine": _txt(c.get("machine") or mid, 80),
               "allowed": [_txt(a, 80) for a in allow],
               "allowed_plain": "every connection" if allow == ["*"] else ", ".join(allow) or "nothing",
               "max_tier": c.get("max_tier") if c.get("max_tier") in ("read", "write", "consent") else "read",
               "revoked": revoked, "revoked_at": _when(c.get("revoked")) if revoked else ""}
        row["plain"] = ("Revoked %s: it can no longer use this gateway." % row["revoked_at"] if revoked else
                        "Can use %s, up to %s." % (row["allowed_plain"], {
                            "read": "reading only", "write": "reading and writing",
                            "consent": "everything, confirmations included"}[row["max_tier"]]))
        acts = []
        if not revoked:
            acts.append(action(
                "revoke-machine", "Revoke this machine",
                "Takes away the access of the machine %s (enrolled as %s): its key stops working at once and it "
                "can no longer use any connection through this gateway. Enroll it again to give access back."
                % (row["machine"], mid),
                ["claude", "command"], command=lotr_cmd(home, "revoke", _q(mid)),
                request={"target": mid}, changes_access=True))
        row["actions"] = acts
        rows.append(row)
    return rows


def gateway_view(home):
    from lotrlib.errors import GatewayError
    from lotrlib.redact import safe_code
    from lotrlib.registry import Registry
    cfg = _read_json(home / "gateway.json") or {}
    mode = cfg.get("mode") if cfg.get("mode") in ("local", "hub", "client", "hybrid") else "local"
    zone = _txt(cfg.get("zone") or home.name, 40)
    g = {"zone": zone, "mode": mode, "home": _txt(home, 300), "connections": [], "machines": [],
         "problem": "", "empty": ""}
    try:
        reg = Registry.load(home / "registry.json")
    except GatewayError as e:
        reg = None
        g["problem"] = ("LOTR's list of connections could not be read (%s). Nothing here can be shown until it "
                        "is fixed." % safe_code(e.code))
    except Exception as exc:                                   # noqa: BLE001
        reg = None
        g["problem"] = "LOTR's list of connections could not be read (%s)." % type(exc).__name__
    status, daemon = ask_status(home, mode) if reg is not None or mode != "client" else (None, {})
    g["daemon"] = daemon
    if reg is not None:
        g["connections"] = connection_rows(home, reg, status, daemon, mode)
        g["machines"] = machine_rows(home, reg)
        g["registry"] = reg
    if not g["connections"] and not g["problem"]:
        g["empty"] = ("No connections yet: Claude cannot reach any service through LOTR. Add one to start.")
    g["machines_note"] = ("Other machines use this gateway through its hub door." if mode == "hub" else
                          "This gateway runs in %s mode: other machines cannot use it, whatever is enrolled." % mode)
    confirm = (status or {}).get("confirm") or ((cfg.get("local") or {}).get("confirm") or "auto")
    g["confirm"] = confirm if confirm in ("auto", "none", "terminal", "dialog") else "auto"
    acts = [
        action("add-connection", "Add a connection",
               "Adds a service to LOTR: Claude can then reach it as you, with the sign-in or key you give it in your "
               "own terminal (never on this page). Reads go through; writes and confirmations follow the rules in "
               "\"What protects each kind of operation\". The command lists the MCP servers Claude Code already "
               "has and the exact command that brings each in; nothing is added until you run one.",
               ["claude", "command"], command=lotr_cmd(home, "pull"), request={"target": zone},
               changes_access=True),
        action("enroll-machine", "Enroll another machine",
               "Lets another machine use this gateway: it gets a key of its own, written to a private file and "
               "never shown here, and can use the connections you allow, up to the tier you choose (reading only "
               "in this command). Replace NEW-MACHINE with its name before you run it.%s" % (
                   "" if mode == "hub" else " This gateway is in %s mode, so it must be turned into a hub first."
                   % mode),
               ["claude", "command"],
               command=lotr_cmd(home, "enroll", "NEW-MACHINE", "--machine", "NEW-MACHINE", "--max-tier", "read",
                                "--secret-out", _q("$HOME/lotr-NEW-MACHINE.secret")),
               request={"target": zone}, changes_access=True),
    ]
    if mode != "client" and g["connections"]:
        acts.insert(0, action("check-now", "Check every connection now",
                              "Asks each connection once whether it answers, in your terminal, and shows the "
                              "result. Nothing is changed.",
                              ["command"], command=lotr_cmd(home, "status", "--check", "--table")))
    if mode == "client":
        acts.insert(0, action("check-now", "Ask the hub", "Asks the hub, in your terminal, which connections work. "
                              "Nothing is changed.", ["command"], command=lotr_cmd(home, "status", "--table")))
    if daemon.get("running") is False:
        acts.insert(0, action("start-gateway", "Start the gateway",
                              "Starts the LOTR gateway in your terminal so Claude can use its connections again. "
                              "It changes no connection and no access.",
                              ["claude", "command"],
                              command=" ".join(["python" if os.name == "nt" else "python3", _q(HERE / "lotrd.py"),
                                                "--home", _q(home)]),
                              request={"target": zone}))
    g["actions"] = acts
    return g


# -------------------------------------------------------------------------------------- what protects what
def protection(gateways):
    rows, unlock = [], "unknown"
    eff = None
    try:
        from lotrlib import unlock as lu
        P = lu._load("gt_unlock_policy")
        if P is not None:
            eff = P.load()
            unlock = "locked" if eff.failed_closed else ("on" if eff.enabled else "off")
    except Exception:                                          # noqa: BLE001 -- unreadable is unknown
        eff, unlock = None, "unknown"
    totals = {t: 0 for t in TIERS}
    for g in gateways:
        for c in g["connections"]:
            for t in TIERS:
                totals[t] += c["ops"][t]
    for tier, scope, label, what in PROTECTED:
        if unlock == "on":
            try:
                level = eff.level(scope)
            except Exception:                                  # noqa: BLE001
                level = "unknown"
        else:
            level = unlock
        level = level if level in LEVEL_WORDS else "unknown"
        r = {"tier": tier, "label": label, "what": what, "scope": scope, "level": level,
             "plain": LEVEL_WORDS[level]}
        if tier in totals:
            r["operations"] = totals[tier]
        if tier == "consent":
            confirms = {g.get("confirm", "auto") for g in gateways}
            r["also"] = ("LOTR's own confirmation is switched off on this gateway (local.confirm none)."
                         if confirms == {"none"} else
                         "LOTR also asks you itself before each one runs, whatever gt unlock says.")
        rows.append(r)
    blocked = totals["deny"]
    return {"unlock": unlock, "rows": rows, "blocked": blocked,
            "note": ("%d operation%s blocked by a connection's own rules: nobody can run %s through LOTR."
                     % (blocked, " is" if blocked == 1 else "s are", "it" if blocked == 1 else "them"))
            if blocked else "",
            "unlock_plain": {"on": "gt unlock is on.", "off": "gt unlock is off: nothing on this list asks for "
                             "Touch ID. LOTR's own read, write and confirmation rules still apply.",
                             "locked": "gt unlock's policy has a problem, so gated actions are refused.",
                             "unknown": "gt unlock could not be read on this machine."}[unlock]}


def outside_servers(gateways):
    """The MCP servers Claude Code talks to directly (names only), and whether LOTR also has each."""
    out, problems = [], []
    try:
        from lotrlib import pull
        entries = []
        for scope, path in pull.default_sources():
            got, src = pull.read_config(path, scope)
            entries += got
            if src.get("problem"):
                problems.append("%s %s" % (src.get("path"), src["problem"]))
        regs = [g["registry"] for g in gateways if g.get("registry") is not None]
        idx = [pull._registry_index(r) for r in regs]
        for e in pull._merge(entries)[:MAX_OUTSIDE]:
            also = None
            for http, stdio in idx:
                if e.get("url") and e.get("type") in ("http", "sse"):
                    also = also or http.get(pull._norm_url(e["url"]))
                elif e.get("command"):
                    also = also or stdio.get(tuple(e["command"]))
            scopes = e.get("scopes") or [e.get("scope")]
            where = ("Claude Code, every project" if "user" in scopes else
                     "Claude Code settings" if "settings" in scopes else "Claude Code, one project")
            out.append({"name": _txt(e.get("name"), 100),
                        "kind": "web" if e.get("type") in ("http", "sse") else "program on this machine",
                        "where": where, "also_in_lotr": _txt(also, 120) if also else ""})
    except Exception as exc:                                   # noqa: BLE001
        problems.append("Claude Code's MCP list could not be read (%s)" % type(exc).__name__)
    return {"servers": out, "problems": [_txt(p, 200) for p in problems],
            "note": ("MCP servers that Claude Code talks to directly are not covered by LOTR: LOTR's read, write "
                     "and confirmation rules, its machine list and its log apply only to calls that go through "
                     "LOTR. Plugins can also bring MCP servers of their own, which are not listed here. To cover "
                     "one, add it to LOTR and then remove it from Claude Code's own list.")}


# --------------------------------------------------------------------------- the connect-a-service wizard
# gt 0.23.0. S1: the wizard asks non-secret choices one per step (the service, work or personal, a short name,
# for a program the runner and the package), then shows what will happen and ONE command to copy into the
# person's own terminal. S2-S5: when gt_ui has wired the lotr-connect / lotr-manage Change kinds and the
# /api/lotr/* routes (GT_UI_LOTR_WIZARD=1), on a Mac with gt unlock on, the same command can be started in a
# Terminal after Touch ID, and its result and a test are shown here. A credential is typed only at that
# terminal's hidden prompt or on the service's own sign-in page; this script and the page never see one.
WIZARD_WIRED_ENV = "GT_UI_LOTR_WIZARD"
WIZARD_ZONES = ("personal", "work")
# (service, template, default name, title, what it reaches) -- the catalog services the wizard names first
WIZARD_SERVICES = (
    ("github", "github", "github", "GitHub", "your repositories, issues and pull requests."),
    ("jira", "atlassian", "jira", "Jira", "your Jira issues and Confluence pages."),
    ("m365", "m365", "m365", "Microsoft 365",
     "your mail, calendar, files and Teams. Needs an app your IT admin allows."),
)
MAX_WIZARD_TEMPLATES = 80
BADGES = {"mcp-oauth": "browser sign-in", "mcp-stdio": "runs a program on this computer", "key": "needs a key",
          "none": "no key needed"}


def wizard_templates(home):
    """The templates LOTR has for "Something else": shipped, catalog and yours, with the archetypes (TODO
    skeletons) and the example left out; a later folder's template wins by name, as setup resolves it.
    Read-only: lotrlib.template_tool.list_templates reads files and nothing else."""
    from lotrlib import conn_templates, template_tool
    weakest = {}
    for e in (conn_templates.bundled_catalog() or {}).get("templates") or []:
        if isinstance(e, dict) and isinstance(e.get("name"), str):
            weakest[e["name"]] = e.get("weakest_fact")
    by_name = {}
    for t in template_tool.list_templates(home)["templates"]:
        name = t.get("name")
        if not isinstance(name, str) or t.get("is_archetype") or name == "example" or \
                t.get("kind") not in ("mcp-oauth", "mcp-stdio", "http", "mcp-http"):
            continue
        connect = (_read_json(t.get("file") or "") or {}).get("connect") or {}
        if t["kind"] in ("mcp-oauth", "mcp-stdio"):
            badge = BADGES[t["kind"]]
        else:
            badge = BADGES["none" if connect.get("auth_scheme") == "none" else "key"]
        by_name[name] = {"name": _txt(name, 60), "summary": _txt(t.get("summary") or "", 200), "kind": t["kind"],
                         "badge": badge, "where": t.get("where"),
                         "facts_unverified": t.get("where") in ("bundled", "catalog")
                         and weakest.get(name) == "unverified"}
    return [by_name[n] for n in sorted(by_name)][:MAX_WIZARD_TEMPLATES]


MAX_IMPORT_ROWS = 50
# P4: the program each runner needs, checked only for the one the person picks (the page shows it on that step)
RUNTIME_FIX = {"npx": "Node.js is not installed (it provides npx). Install it (on a Mac: brew install node), then "
                      "open a new terminal.",
               "uvx": "uv is not installed (it provides uvx). Install it (on a Mac: brew install uv), then open a "
                      "new terminal.",
               "docker": "Docker is not installed. Install Docker Desktop and start it."}


def wizard_runtimes():
    """{runner: {"ok", "fix"}}: is npx / uvx / docker on PATH? Nothing is run (lotrlib.runtimes.which)."""
    from lotrlib import runtimes
    out = {}
    for prog, fix in RUNTIME_FIX.items():
        try:
            ok = bool(runtimes.which(prog))
        except Exception:                                      # noqa: BLE001 -- unknown reads as missing
            ok = False
        out[prog] = {"ok": ok, "fix": "" if ok else fix}
    return out


def wizard_imports(home, reg):
    """P4b: what `lotr setup-all` (no --apply) would do with each MCP server Claude Code has, for one gateway:
    the same read-only plan, in-process, with no server contacted (probe off) and Claude Code's files only. Each
    row: id, name, how it runs, and whether the page may offer it (`can`), else why not in plain words."""
    from lotrlib import pull, setup_all
    import re as _re
    report = pull.scan(home, reg, probe=False, desktop=False, prefix=["lotr"])
    rows = []
    for r in setup_all.public(setup_all.plan(home, report))["rows"][:MAX_IMPORT_ROWS]:
        cid = r.get("id") if isinstance(r.get("id"), str) else ""
        can = r.get("action") != "skip" and bool(_re.match(r"^[a-z0-9][a-z0-9._-]*@[a-z0-9][a-z0-9._-]*$", cid))
        why = ""
        if not can:
            why = "already in LOTR" if r.get("state") == "already connected" else _txt(r.get("reason") or r.get(
                "state") or "it cannot be brought in from this page", 200)
        rows.append({"id": _txt(cid, 100), "name": _txt(r.get("name"), 100),
                     "kind": "web" if r.get("transport") in ("http", "sse") else "program on this machine",
                     "can": can, "creates": _txt(r.get("creates") or "", 200), "why": why})
    return {"rows": rows, "problems": [_txt(p, 200) for p in report.get("problems") or []][:5]}


def unlock_fix():
    """The command that turns gt unlock on (gt core's gt_unlock.py, where lotrlib.unlock finds gt), or None."""
    try:
        from lotrlib import unlock as lu
        script = Path(lu.hooks_dir()) / "gt_unlock.py"
    except Exception:                                          # noqa: BLE001
        return None
    if not script.is_file():
        return None
    return action("turn-on-unlock", "Turn on gt unlock (Terminal)",
                  "Turns gt unlock on in your terminal: you choose Touch ID there. Then this page can start a "
                  "connection in a Terminal window after one Touch ID. Until then, copy the command it shows.",
                  ["command"], command=" ".join(["python" if os.name == "nt" else "python3", _q(script), "policy",
                                                 "enable"]))


def wizard_prereq(zones, setup, gateways, wired, mac, unlock):
    """L0: what must be true before a connection can start, each row with a fix; `missing` when any row is not
    ok (the page shows the panel only then)."""
    rows = []
    if not zones:
        rows.append({"id": "installed", "ok": False, "text": "LOTR is not set up on this machine yet.",
                     "fix": setup.get("personal")})
    else:
        rows.append({"id": "installed", "ok": True, "text": "LOTR is set up.", "fix": None})
        stopped = [g for g in gateways if g.get("zone") in zones and (g.get("daemon") or {}).get("running") is False]
        start = next((a for g in stopped for a in g.get("actions") or [] if a.get("kind") == "start-gateway"), None)
        rows.append({"id": "running", "ok": not stopped,
                     "text": "The gateway is running." if not stopped else
                             "The gateway is not running, so Claude cannot use a new connection yet.",
                     "fix": start})
    if wired and mac:
        words = {"on": "gt unlock is on.",
                 "off": "gt unlock is off: you can still copy the command, or turn it on (Terminal).",
                 "locked": "gt unlock's policy has a problem, so this page can only give you the command to copy.",
                 "unknown": "gt unlock could not be read, so this page can only give you the command to copy."}
        rows.append({"id": "unlock", "ok": unlock == "on", "text": words.get(unlock, words["unknown"]),
                     "fix": unlock_fix() if unlock == "off" else None})
    return {"missing": any(not r["ok"] for r in rows), "rows": rows}


def wizard_block(homes, gateways, claude_requests, unlock):
    """The wizard's data: which zones have a gateway that can take a connection (and the command prefix for
    it), what to offer for a zone that has none (owner ruling 2026-11-12: work and personal never mix; a work
    account on the personal gateway is refused and a work gateway is offered first), the catalog services,
    and the templates for "Something else". route is "terminal" only when gt_ui has wired the wizard, this is a
    Mac and gt unlock is on (spec F4: the dialog must name the change); otherwise "command" (the page copies),
    with `route_why` saying why when the wiring is there."""
    zones, imports = {}, {}
    for home, g in zip(homes, gateways):
        z = g.get("zone")
        if z not in WIZARD_ZONES or z in zones:
            continue
        can, why = True, ""
        if g.get("mode") == "client":
            can, why = False, "This machine uses a hub; connections are added on the hub."
        elif g.get("problem"):
            can, why = False, g["problem"]
        zones[z] = {"zone": z, "mode": g.get("mode"), "can_add": can, "why": why, "prefix": lotr_cmd(home),
                    "ids": [c["id"] for c in g.get("connections") or []],
                    "running": (g.get("daemon") or {}).get("running")}
        if can and g.get("registry") is not None:
            try:
                imports[z] = wizard_imports(home, g["registry"])
            except Exception as exc:                           # noqa: BLE001 -- the list is optional
                imports[z] = {"rows": [], "problems": ["Claude Code's MCP list could not be read (%s)."
                                                       % type(exc).__name__]}
    setup = {}
    for z in WIZARD_ZONES:
        if z in zones:
            continue
        home = Path.home() / ".config" / "gt-lotr" / z
        setup[z] = action(
            "set-up-zone", "Set up a %s gateway" % z,
            "Creates an empty LOTR gateway for %s accounts on this machine (local mode). %s accounts are kept apart "
            "from the others, so they get a gateway of their own; nothing can be reached until you add a "
            "connection to it." % (z, z.capitalize()),
            ["claude", "command"], command=lotr_cmd(home, "init", "--zone", z, "--mode", "local"),
            request={"target": z})
    first = homes[0] if homes else Path.home() / ".config" / "gt-lotr" / "personal"
    try:
        templates = wizard_templates(first)
        templates_problem = ""
    except Exception as exc:                                   # noqa: BLE001 -- the list is optional
        templates, templates_problem = [], "LOTR's setup files could not be listed (%s)." % type(exc).__name__
    have = {t["name"] for t in templates}
    services = [{"id": sid, "template": tpl, "name": name, "title": title, "what": what,
                 "available": tpl in have}
                for sid, tpl, name, title, what in WIZARD_SERVICES]
    mac = sys.platform == "darwin"
    # P4 (wizard-ux-spec A2, L1): one card for an address, one to bring in Claude Code's own MCP servers
    services.append({"id": "url", "template": None, "name": "", "available": True,
                     "title": "Paste an address", "what": "an MCP server's URL, like https://mcp.example.com/mcp."})
    services.append({"id": "stdio", "template": None, "name": "", "available": True,
                     "title": "A program on this Mac" if mac else "A program on this computer",
                     "what": "an MCP server that runs here."})
    services.append({"id": "template", "template": None, "name": "", "available": bool(templates),
                     "title": "Something else", "what": "any service LOTR has a setup file for."})
    can_import = sum(1 for z in imports.values() for r in z["rows"] if r["can"])
    services.append({"id": "import", "template": None, "name": "", "available": can_import > 0,
                     "title": "Bring in the MCP servers Claude Code has",
                     "what": ("%d can come in, each with LOTR's rules." % can_import) if can_import else
                             "there is nothing to bring in right now.",
                     "note": "" if can_import else (
                         "Every MCP server Claude Code has is already in LOTR, needs a key or a sign-in first, or "
                         "there is none." if any(z["rows"] for z in imports.values()) else
                         "Claude Code has no MCP servers of its own on this machine.")})
    research = action(
        "research-template", "Ask Claude to research a setup file",
        "Asks Claude to research the service you name and write a setup file (a template) for it, with the sources "
        "it used. Nothing is connected: you set it up afterwards, here or in your terminal.",
        ["claude"], request={"target": "templates"})
    wired = os.environ.get(WIZARD_WIRED_ENV) == "1"
    route, why = "command", ""
    if wired and mac and unlock == "on":
        route = "terminal"
    elif wired and not mac:
        why = "On this computer, start it from a terminal."
    elif wired:
        why = "Turn on gt unlock to start this from the page. Until then, copy the command."
    attempts = []
    if wired:
        try:
            import lotr_ui_wizard
            attempts = lotr_ui_wizard.open_attempts()
        except Exception:                                      # noqa: BLE001 -- the list is optional
            attempts = []
    try:
        runtimes = wizard_runtimes()
    except Exception:                                          # noqa: BLE001 -- the check is optional
        runtimes = {}
    return {"route": route, "route_why": why, "wired": wired, "unlock": unlock,
            "platform": "mac" if mac else ("windows" if os.name == "nt" else "other"),
            "zones": zones, "setup_zone": setup, "services": services, "templates": templates,
            "templates_problem": templates_problem, "claude_requests": claude_requests, "research": research,
            "open_attempts": attempts, "imports": imports, "runtimes": runtimes,
            "address_example": "https://mcp.example.com/mcp",
            "prereq": wizard_prereq(zones, setup, gateways, wired, mac, unlock)}


# ------------------------------------------------------------------------------------------------ the page
def claude_requests_on():
    path = Path.home() / ".claude" / "vault-config.json"
    if not path.exists():
        return True  # no config file: registry default is on
    cfg = _read_json(path)
    # the file exists: unreadable, not JSON or not an object is off; a missing key is on
    return isinstance(cfg, dict) and cfg.get(CLAUDE_REQUESTS, "on") == "on"


def headline(gateways):
    conns = [c for g in gateways for c in g["connections"]]
    machines = [m for g in gateways for m in g["machines"] if not m["revoked"]]
    counts = {}
    for c in conns:
        counts[c["state"]] = counts.get(c["state"], 0) + 1
    words = {"connected": "works", "needs sign-in": "needs sign-in", "error": "not working",
             "not used yet": "not used yet", "disabled": "turned off", "unknown": "unknown"}
    parts = ["%d %s" % (counts[s], words[s]) for s in ("error", "needs sign-in", "connected", "not used yet",
                                                         "disabled", "unknown") if counts.get(s)]
    summary = "%d connection%s%s. %d machine%s enrolled." % (
        len(conns), "" if len(conns) == 1 else "s", (": " + ", ".join(parts)) if parts else "",
        len(machines), "" if len(machines) == 1 else "s")
    if any(g["problem"] for g in gateways):
        return "needs attention", "LOTR's connection list needs attention", summary
    if any(c["state"] in ("error", "needs sign-in") for c in conns):
        return "needs attention", "Some LOTR connections need attention", summary
    if any(g["daemon"].get("running") is False for g in gateways):
        return "unknown", "The LOTR gateway is not running", summary
    if not conns:
        return "not set up", "LOTR is set up, with no connections yet", summary
    if all(c["state"] == "unknown" for c in conns):
        return "unknown", "LOTR cannot tell from here whether its connections work", summary
    return "operational", "LOTR is working", summary


def gather():
    homes = gateway_homes()
    gateways = []
    for h in homes:
        try:
            gateways.append(gateway_view(h))
        except Exception as exc:                               # noqa: BLE001
            gateways.append({"zone": _txt(h.name, 40), "mode": "unknown", "home": _txt(h, 300), "connections": [],
                             "machines": [], "actions": [], "daemon": {"running": None, "message": ""},
                             "empty": "", "machines_note": "", "confirm": "auto",
                             "problem": "This gateway could not be read (%s)." % type(exc).__name__})
    d = {"v": 1, "gateways": gateways, "protection": protection(gateways), "outside": outside_servers(gateways),
         "claude_requests": claude_requests_on(), "actions": []}
    try:
        d["wizard"] = wizard_block(homes, gateways, d["claude_requests"], d["protection"]["unlock"])
    except Exception as exc:                                   # noqa: BLE001 -- the rest of the page still shows
        d["wizard"] = {"problem": "The connect wizard could not read LOTR (%s)." % type(exc).__name__}
    for g in gateways:
        g.pop("registry", None)
    if not gateways:
        home = Path(os.environ.get("LOTR_HOME") or (Path.home() / ".config" / "gt-lotr" / "personal"))
        d.update(state="not set up", headline="LOTR is not set up on this machine",
                 summary=("LOTR is the one gateway Claude uses to reach services such as GitHub, Jira or "
                          "Microsoft 365, with rules for what it may read, change or must ask you first. "
                          "There is no gateway on this machine yet."))
        d["actions"].append(action(
            "set-up", "Set up LOTR",
            "Creates an empty LOTR gateway on this machine (local mode: only this machine uses it). Nothing can be "
            "reached until you add a connection, so nobody gains access by this step alone.",
            ["claude", "command"], command=lotr_cmd(home, "init", "--zone", "personal", "--mode", "local"),
            request={"target": "personal"}))
    else:
        d["state"], d["headline"], d["summary"] = headline(gateways)
    if not d["claude_requests"]:
        d["actions"].append(action(
            "allow-requests", "Let this page ask Claude",
            "Turns on requests to Claude from gt's pages (ui_claude_requests on). A request is only saved for "
            "Claude to read; Claude asks you before anything runs. Touch ID confirms this change.",
            ["setting"], setting={"name": CLAUDE_REQUESTS, "value": "on"}))
    d["proposable"] = proposable(d)
    return d


def proposable(tree):
    """gt_ui accepts a request from this page only if it is one the page was shown: every action with the
    "claude" route, as the page sends it ({action, label, summary} and the request's target, if any)."""
    out, stack = [], [tree]
    while stack:
        v = stack.pop()
        if isinstance(v, dict):
            if isinstance(v.get("routes"), list) and "claude" in v["routes"] and isinstance(v.get("kind"), str):
                p = {"action": v["kind"], "label": v.get("label"), "summary": v.get("summary")}
                req = v.get("request") if isinstance(v.get("request"), dict) else {}
                if req.get("target"):
                    p["target"] = req["target"]
                out.append({"kind": "lotr-request", "payload": p})
            stack.extend(v.values())
        elif isinstance(v, list):
            stack.extend(v)
    return out


def main():
    box = {}

    def work():
        try:
            box["d"] = gather()
        except Exception as exc:                               # noqa: BLE001
            box["d"] = {"v": 1, "state": "unknown", "headline": "The LOTR page could not read LOTR",
                        "summary": "Reading LOTR stopped (%s)." % type(exc).__name__, "gateways": [],
                        "protection": {"unlock": "unknown", "rows": []}, "outside": {"servers": []}, "actions": []}
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(TOTAL_TIMEOUT)
    d = box.get("d") or {"v": 1, "state": "unknown", "headline": "LOTR did not answer in time",
                         "summary": "Reading LOTR took more than %d seconds; try again." % TOTAL_TIMEOUT,
                         "gateways": [], "protection": {"unlock": "unknown", "rows": []},
                         "outside": {"servers": []}, "actions": []}
    sys.stdout.write(json.dumps(d, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    os._exit(0)                    # a daemon thread still waiting must not hold the page


if __name__ == "__main__":
    main()
