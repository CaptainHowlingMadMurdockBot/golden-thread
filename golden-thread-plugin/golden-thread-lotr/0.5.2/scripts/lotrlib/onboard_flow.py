"""`lotr onboard NAME --url URL | --package SPEC`: from "I have this MCP" to a checked template (gt-lotr 0.5.1, plan phase 38).

    resolve(home, name, url)  -> {"source": "catalog" | "setup_file" | None, "template", "path_differs"}   (no network)
    plan(home, name, url, net=None, probe_fn=None) -> {"source", "template", "archetype", "scheme", "challenge",
                                                       "status", "reason", "card", "hosts", "fetches", "tpl"}
    build(home, name, target, net=None, force=False, today=None, probe_fn=None, expect=None)
                              -> {"status", "name", "archetype", "probe", "wrote", "facts_file", "problems",
                                  "facts_problems", "next"}

`plan` is what a person reads before approving: it writes nothing, and `card` holds only the sentences of PHRASES,
with host names and scopes that pass a strict rule in the gaps. `build` writes the setup file, which decides where a
credential is later sent, so its address is the one the PERSON typed, never one an answer names. With
`expect="ARCHETYPE:SCHEME"` (what `plan` said) a different answer writes nothing.

The probe (onboard_probe) names the archetype; this module copies that archetype under the new name and fills in ONLY
what the probe observed: the endpoint, its host, the auth scheme, the scopes the server advertises, or the launcher
and package. The vendor's free text is never copied. What cannot be observed stays a TODO and the result says so.
It also writes the fact sheet (NAME.facts.json) beside the template: the source of each fact is the endpoint itself,
with the probe's verification state, so `lotr template facts-check` reads it like any research run's sheet.

It touches no credential: the template holds a REFERENCE (`store:NAME-key`), the fact sheet holds none, and nothing here
reads the store. The stage after this one is the existing `lotr setup`, which asks where the credential goes and
signs a person in only in their own terminal.

Statuses: template_ready | template_not_ready | template_exists | no_template_fits | unsupported | plan_changed |
refused | unreachable.
"""
import json
import re
import urllib.parse
from datetime import date
from pathlib import Path

from . import conn_templates as ct
from . import facts, oauth, onboard_probe, shaping, template_tool
from .errors import GatewayError
from .util import atomic_write

_NAME = re.compile(r"^[a-z][a-z0-9_.-]{0,39}$")
RESERVED = ("discover", "agent", "compare", "tune")      # `lotr onboard <word>` is a sub-command, not a template name

SHOWN_SCOPES, SHOWN_SCOPE_CHARS = 8, 40
# The page cuts a card line at CARD_LINE_CHARS, which can leave a long host seeming to end in another domain. So a
# host over CARD_HOST_CHARS is not named at all; with two of that length the longest line still fits.
CARD_LINE_CHARS, CARD_HOST_CHARS = 300, 100
_CUT_AT = 80                                              # onboard_probe cuts a scope here: that long may be cut
_SCOPE_TOKEN = re.compile(r"[\x21\x23-\x5b\x5d-\x7e]+")       # RFC 6749 scope-token
_PRIVATE = re.compile(r"(ssrf|private|loopback|link-local|metadata address)")
_SERVER_KINDS = ("mcp-oauth", "mcp-oauth-preregistered", "mcp-http-key", "sse-bridge", "stdio-binary")

SERVICE_NAMES = {
    "atlassian": "Atlassian", "github": "GitHub", "gitlab": "GitLab", "google-calendar": "Google Calendar",
    "google-docs": "Google Docs", "google-drive": "Google Drive", "google-gmail": "Gmail",
    "google-sheets": "Google Sheets", "google-tasks": "Google Tasks", "linear": "Linear", "m365": "Microsoft 365",
    "notion": "Notion", "openai-compatible": "OpenRouter", "pagerduty": "PagerDuty", "sentry": "Sentry",
    "slack": "Slack", "tailscale": "Tailscale", "twilio": "Twilio", "unifi": "UniFi"}

# Everything a card or a stop can say. Nothing a server wrote is ever added to these but a checked host or scope.
PHRASES = {
    "known": "This is %s, which LOTR already knows; it uses LOTR's ready setup.",
    "other_path": "LOTR uses the address in its %s setup, not the path you pasted.",
    "resume": "LOTR already has a setup file for this address; it continues from it.",
    "browser": "%s signs in with your browser; you sign in at %s.",
    "browser_unnamed": "%s signs in with your browser; the Terminal shows where before you sign in.",
    "registers": "It lets LOTR register itself, so you need no app.",
    "scopes": "It asks for: %s.",
    "scope_one": "It asks for 1 permission; the Terminal lists it before you sign in.",
    "scope_count": "It asks for %s permissions; the Terminal lists them before you sign in.",
    "app": ("It needs an app you create at the service first. LOTR writes the setup file and stops; "
            "Claude can help fill it in."),
    "key": "%s asks for a key.",
    "unstated": ("The server did not say how it takes the key; LOTR sends it as a Bearer token and the test "
                 "shows if that is wrong."),
    "open": "It answered with no sign-in. A tool may still ask for one; the test shows that.",
    "bridge": "An older kind of MCP server; LOTR runs a small bridge program for it.",
    "program": ("This is a program download, not a server. LOTR writes the setup file and stops; "
                "Claude can help fill it in."),
    "asked": "gt asked %s, with no key, password or cookie. Nothing was set up.",
    "asked_two": "gt asked %s and its sign-in server %s, with no key, password or cookie. Nothing was set up.",
    "unreachable": "The server did not answer at that address.",
    "private": "That address is a private network address.",
    "refused": "LOTR would not use that address.",
    "plan_changed": ("The server answered differently than when you checked it, so nothing was added. "
                     "Press the button again."),
}
UNSUPPORTED = dict(onboard_probe.UNSUPPORTED_NOTES, **{
    "not-mcp": ("This does not answer as an MCP server. A plain web API cannot be set up from its address yet; "
                "Claude can help write a setup file.")})


def secret_in(text):
    """-> a rule id when `text` holds a credential-shaped string, else None (never the string)."""
    found = shaping.scan_credentials(text)
    return found[0]["rule"] if found else None


def _host(probe):
    obs = probe.get("observed") or {}
    url = obs.get("url") or ""
    h = urllib.parse.urlsplit(url).hostname if url else None
    if h:
        return h
    hosts = obs.get("hosts") or []
    return hosts[0].split(":")[0] if hosts else None


def _check_name(name):
    if not isinstance(name, str) or not _NAME.match(name) or name in RESERVED:
        raise GatewayError("template_invalid", "the template name must be a lowercase id like 'acme' (letters, digits, - _ .)")


# -- the address -------------------------------------------------------------------------------

def _web(url):
    """The parts of an http(s) address with a host, else None."""
    try:
        parts = urllib.parse.urlsplit(url.strip())
        parts.port                                                    # noqa: B018 (ValueError on a bad port)
    except (ValueError, AttributeError):
        return None
    return parts if parts.scheme in ("http", "https") and parts.hostname else None


def _stored(url):
    """The form a setup file holds (oauth.safe_url), or None when that form would not be the typed address:
    safe_url cuts at 200 characters, which can end a host in another domain, and writes ? for a space or a
    non-ASCII character."""
    if _web(url) is None:
        return None
    full = oauth._safe_url(url.strip())
    return full if oauth.safe_url(url.strip()) == full else None


def _unstorable(target):
    """True for an address that must not be used because its stored form would differ. A download address too: the
    fact sheet records its host."""
    return _web(target) is not None and _stored(target) is None


def _pinned(probe, target):
    """The probe's answer with the address taken from what the person typed, so nothing a server says can
    choose where the setup file sends a credential."""
    stored = _stored(target)
    if probe.get("kind") != "url" or stored is None:
        return probe
    obs = dict(probe.get("observed") or {}, url=stored, hosts=[urllib.parse.urlsplit(stored).netloc])
    return dict(probe, observed=obs)


def _address(tpl):
    c = tpl.get("connect") or {}
    return c.get("url") or c.get("base_url")


def _same_place(a, b):
    return (a.port or 443) == (b.port or 443) and a.path.rstrip("/") == b.path.rstrip("/") and not a.query


def _catalog_match(home, parts):
    """-> (template, its address parts) from the signed catalog for exactly this host, else None. A loopback
    host names no service (a local program may answer there), and a host two templates share is not guessed."""
    if parts.hostname in ct._LOOPBACK:
        return None
    hits = []
    for t in ct.load_templates(ct.catalog_dirs(home), home).values():
        at = _web(_address(t))
        if at is not None and at.hostname == parts.hostname:
            hits.append((t, at))
    exact = [h for h in hits if _same_place(parts, h[1])]
    pick = exact if len(exact) == 1 else hits
    if len(pick) != 1:
        return None
    # `lotr setup T` takes your own T before the catalog's: then it is "the ready setup" only for the same address
    own = ct.load_templates([Path(home) / "connections"], home).get(pick[0][0]["name"])
    if own is not None and _address(own) != _address(pick[0][0]):
        return None
    return pick[0]


def _own_file(home, name, url):
    """Your connections/NAME.json, when it is what `setup NAME` would run and it was written for this address."""
    dest = Path(home) / "connections" / ("%s.json" % name)
    stored = _stored(url)
    if stored is None or not dest.is_file():
        return None
    tpl = ct.load_templates(ct.template_dirs(home), home).get(name)
    if tpl is None or Path(tpl["source"]) != dest:
        return None
    c = tpl.get("connect") or {}
    if tpl.get("kind") == "mcp-stdio":
        return tpl if c.get("bridge") == "sse" and stored in (c.get("command") or []) else None
    return tpl if c.get("url") == stored else None


def resolve(home, name, url):
    """Does LOTR already hold the setup for this address? Reads files only; nothing is sent."""
    _check_name(name)
    parts = _web(url)
    if parts is not None:
        hit = _catalog_match(home, parts)
        if hit is not None:
            return {"source": "catalog", "template": hit[0]["name"], "path_differs": not _same_place(parts, hit[1])}
        if _own_file(home, name, url) is not None:
            return {"source": "setup_file", "template": name, "path_differs": False}
    return {"source": None, "template": None, "path_differs": False}


# -- the card ----------------------------------------------------------------------------------

def known_card(found):
    """The card lines for a `resolve` answer that needs no probe."""
    if found["source"] == "setup_file":
        return [PHRASES["resume"]]
    if found["source"] != "catalog":
        return []
    label = SERVICE_NAMES.get(found["template"], found["template"])
    return [PHRASES["known"] % label] + ([PHRASES["other_path"] % label] if found["path_differs"] else [])


def _slot_host(host):
    return host if isinstance(host, str) and len(host) <= 253 and oauth._METADATA_HOST.fullmatch(host) else None


def _shown_scope(scope):
    if not isinstance(scope, str) or len(scope) >= _CUT_AT or not oauth._HINT_SCOPE.fullmatch(scope):
        return None
    if "://" in scope:
        scope = scope.rsplit("/", 1)[1]                   # an address-shaped scope: its last path segment
    return scope if len(scope) <= SHOWN_SCOPE_CHARS and oauth._HINT_SCOPE.fullmatch(scope) else None


def _scope_lines(scopes):
    if not isinstance(scopes, list) or not scopes:
        return []
    n = len(scopes)
    if n <= SHOWN_SCOPES:
        shown = [_shown_scope(s) for s in scopes]
        if all(shown):
            line = PHRASES["scopes"] % ", ".join(shown)
            if len(line) <= CARD_LINE_CHARS:
                return [line]
    if n == 1:
        return [PHRASES["scope_one"]]
    # the probe keeps MAX_SCOPES at most, so a full list may be a longer one
    return [PHRASES["scope_count"] % ("%d or more" % n if n >= onboard_probe.MAX_SCOPES else n)]


def _card_host(host):
    host = _slot_host(host)
    return host if host and len(host) <= CARD_HOST_CHARS else None


def _card(best, scheme, obs, host, fetches):
    named = _card_host(host)
    start, mid = named or "This server", named or "this server"
    if best == "mcp-oauth":
        auth = _card_host(obs.get("auth_host"))
        lines = [PHRASES["browser"] % (start, auth) if auth else PHRASES["browser_unnamed"] % start,
                 PHRASES["registers"]] + _scope_lines(obs.get("scopes"))
    elif best == "mcp-oauth-preregistered":
        lines = [PHRASES["app"]]
    elif best == "mcp-http-key" and scheme == "none":
        lines = [PHRASES["open"]]
    elif best == "mcp-http-key":
        lines = [PHRASES["key"] % start] + ([PHRASES["unstated"]] if obs.get("challenge") == "unstated" else [])
    else:
        lines = [PHRASES["bridge" if best == "sse-bridge" else "program"]]
    if fetches:
        issuer = _card_host(obs.get("issuer_host")) if best.startswith("mcp-oauth") else None
        lines.append(PHRASES["asked_two"] % (mid, issuer) if issuer and issuer != host else PHRASES["asked"] % mid)
    return lines


def _scheme(best, obs):
    """The SCHEME half of `--expect ARCHETYPE:SCHEME`, from a closed list."""
    if best == "mcp-http-key":
        return "none" if obs.get("auth_scheme") == "none" else "bearer"
    if best in ("mcp-oauth", "mcp-oauth-preregistered"):
        return "oauth"
    return "sse" if best == "sse-bridge" else "none"


def _template_scheme(tpl):
    c = tpl.get("connect") or {}
    if tpl.get("kind") == "mcp-oauth":
        return "oauth"
    if tpl.get("kind") == "mcp-stdio" and c.get("bridge") == "sse":
        return "sse"
    return c.get("auth_scheme") or "none"


def _planned(**found):
    out = {"source": None, "template": None, "archetype": None, "scheme": None, "challenge": None, "status": "ok",
           "reason": None, "card": [], "hosts": [], "fetches": 0, "tpl": None}
    out.update(found)
    return out


def plan(home, name, url, *, net=None, probe_fn=None):
    """What onboarding this address would do, for a person to read first. Writes nothing."""
    found = resolve(home, name, url)
    parts = _web(url)
    typed = [parts.hostname] if parts is not None and _slot_host(parts.hostname) else []
    if found["source"]:
        tpl = ct.get_template(home, found["template"])
        hosts = [h for h in (tpl.get("network") or {}).get("hosts", []) if _slot_host(h)]
        return _planned(source=found["source"], template=found["template"], archetype=tpl.get("archetype"),
                        scheme=_template_scheme(tpl), card=known_card(found), hosts=hosts or typed, tpl=tpl)
    if parts is None or _unstorable(url):
        return _planned(status="refused", card=[PHRASES["refused"]])
    spec = url.strip()
    probe = (probe_fn or onboard_probe.probe)(spec, net=net)
    status, best, reason = probe.get("status"), probe.get("best"), probe.get("reason")
    obs = probe.get("observed") or {}
    n = probe.get("requests")
    fetches = max(0, min(n, onboard_probe.MAX_REQUESTS)) if isinstance(n, int) else 0
    if status == "unsupported" and reason in tuple(UNSUPPORTED):
        return _planned(status=status, reason=reason, card=[UNSUPPORTED[reason]], hosts=typed, fetches=fetches)
    if status == "unreachable":
        return _planned(status=status, card=[PHRASES["unreachable"]], hosts=typed, fetches=fetches)
    refused = _planned(status="refused", card=[PHRASES["refused"]], hosts=typed, fetches=fetches)
    if status != "ok" or best not in _SERVER_KINDS:
        if _PRIVATE.search(str(probe.get("note") or "")):         # picks a sentence; the note is never shown
            refused["card"] = [PHRASES["private"]]
        return refused
    probe = _pinned(probe, spec)
    obs = probe.get("observed") or {}
    tpl = fill_template(name, probe)
    if secret_in(json.dumps(tpl)):
        return refused
    scheme = _scheme(best, obs)
    challenge = obs.get("challenge") if obs.get("challenge") in ("bearer", "unstated") else None
    return _planned(archetype=best, scheme=scheme, challenge=challenge, hosts=typed, fetches=fetches, tpl=tpl,
                    card=_card(best, scheme, obs, typed[0] if typed else None, fetches))


# -- the setup file ----------------------------------------------------------------------------

def fill_template(name, probe):
    """The picked archetype, copied under `name`, with only the probe's observations filled in."""
    best = probe["best"]
    tpl = template_tool.new_template(name, None, archetype=best)
    obs = probe.get("observed") or {}
    c = tpl["connect"]
    tpl.pop("docs", None)
    tpl.pop("smoke", None)                          # a smoke tool needs a signed-in listing: a later phase
    host = _host(probe)
    if probe.get("kind") == "url":
        url = obs["url"]
        if best in ("mcp-oauth", "mcp-oauth-preregistered", "mcp-http-key"):
            c["url"] = url
            tpl["network"] = {"hosts": [host]}
            tpl["summary"] = "MCP server at %s" % host
            c["identity"] = "your account at %s" % host
            c["description"] = "%s (hosted MCP)" % host
            if best != "mcp-http-key":
                # a scope that may have been cut is not the one the server named, so it is not copied
                scopes = [s for s in obs.get("scopes") or []
                          if isinstance(s, str) and len(s) < _CUT_AT and _SCOPE_TOKEN.fullmatch(s)]
                if scopes:
                    c["scopes"] = scopes
            else:
                scheme = _scheme(best, obs)
                c["auth_scheme"] = scheme
                if scheme == "none":
                    c.pop("credential_ref", None)
        elif best == "sse-bridge":
            c["command"] = [url if str(x).startswith("https://todo-host") else x for x in c["command"]]
            tpl["summary"] = "Legacy SSE MCP server at %s" % host
            c["identity"] = "your account at %s" % host
            c["description"] = "%s (legacy SSE via mcp-remote)" % host
    else:
        pkg, command = obs.get("package"), obs.get("command")
        label = pkg or "the downloaded program"
        tpl["summary"] = "Local MCP server %s" % label
        c["identity"] = "you"
        c["description"] = "%s (%s)" % (label, command)
        c["env_refs"] = {}
        if best == "stdio-npx":
            c["command"] = ["npx", "-y", pkg]
        elif best == "stdio-uvx":
            c["command"] = ["uvx", pkg]
        elif best == "stdio-docker":
            c["command"] = ["docker", "run", "-i", "--rm", pkg]
        tpl["notes"] = tpl.get("notes", []) + [
            "If the program needs a key, add NAME: store:secret-name under connect.env_refs; the secret lives there."]
    tpl["notes"] = [n for n in tpl.get("notes", []) if not n.startswith("Started from")] + [
        "Drafted by `lotr onboard` from what the server answered; run `lotr setup %s` in your own terminal." % name]
    return tpl


def _fact(i, field, value, claim, source, today, state, evidence):
    return {"id": "f%d" % i, "field": field, "value": value, "claim": claim, "source": source, "retrieved": today,
            "state": state, "evidence": evidence[:380]}


def fact_sheet(name, probe, tpl, today):
    best = probe["best"]
    cand = (probe.get("candidates") or [{}])[0]
    state = cand.get("state") if cand.get("state") in facts.STATES else "unverified"
    ev = "; ".join((cand.get("evidence") or probe.get("evidence") or [])[:3]) or "observed by lotr onboard"
    obs = probe.get("observed") or {}
    url = obs.get("url")
    out, i = [], 0
    opens = ["Nothing about the account, plan or permissions was checked: no credential was sent.",
             "Tools were not listed: that needs a signed-in connection (lotr setup, then lotr onboard discover)."]
    if probe.get("kind") == "url":
        i += 1                                       # a bridge holds the address in its command, and no hosts
        field = "connect.command" if best == "sse-bridge" else "connect.url"
        out.append(_fact(i, field, tpl["connect"].get(field.split(".")[1]),
                         "the endpoint answered an MCP probe as a %s server" % best, url, today, state, ev))
        if "network" in tpl:
            i += 1
            out.append(_fact(i, "network.hosts", tpl["network"]["hosts"], "the endpoint is served from this host", url,
                             today, state, "the host of the URL the probe was given"))
        if best == "mcp-http-key":
            i += 1
            out.append(_fact(i, "connect.auth_scheme", tpl["connect"]["auth_scheme"],
                             "the server's authentication is %s" % tpl["connect"]["auth_scheme"], url, today, state, ev))
        if best.startswith("mcp-oauth") and tpl["connect"].get("scopes"):
            i += 1
            out.append(_fact(i, "connect.scopes", tpl["connect"]["scopes"],
                             "the server advertises these scopes", url, today, state, ev))
        if best == "mcp-oauth-preregistered":
            if obs.get("registration_endpoint") is False:
                why = "The server advertises no registration endpoint"
            elif obs.get("pkce") is False:
                why = "The server advertises no PKCE method"
            else:
                why = "The server answers without a sign-in but publishes sign-in details"
            opens.append(why + ": create an OAuth app and set connect.app_setup_url.")
        if best == "mcp-oauth" and not obs.get("registration_endpoint"):
            opens.append("The authorization server's metadata was not read, so dynamic registration is unconfirmed.")
    else:
        pkg = obs.get("package")
        page = None
        if best == "stdio-npx" and pkg:
            page = "https://www.npmjs.com/package/%s" % re.sub(r"(?<=.)@[^@/]+$", "", pkg)
        elif best == "stdio-uvx" and pkg:
            page = "https://pypi.org/project/%s/" % re.split(r"==|@", pkg)[0]
        if page:
            i += 1
            out.append(_fact(i, "connect.command", tpl["connect"]["command"],
                             "the package was named by the person running onboard", page, today, "unverified",
                             "the registry was not queried; the name was typed by the person"))
        opens.append("The package was not looked up or run: pin the version and read its page before the first run.")
    if not out:
        opens.append("No source page could be cited for this archetype, so the fact sheet holds no fact: "
                     "`lotr template facts-check` will say so until you add one.")
    return {"schema": 1, "template": name, "service": _host(probe) or obs.get("package") or name, "archetype": best,
            "researched": today, "researcher": "lotr onboard (probe)", "facts": out,
            "choices": [{"decision": "archetype %s" % best,
                         "because": "the probe's evidence: %s" % ev[:300], "facts": [f["id"] for f in out]}],
            "open": opens}


def _next(name, target_file, problems, ready):
    if ready:
        return ["lotr setup %s     (in your own terminal: it checks the runtime, asks where the credential goes, "
                "signs you in if needed, adds the connection and tests it)" % name]
    return ["edit it: vim %s" % target_file, "check it: lotr template check %s" % name,
            "then: lotr setup %s" % name]


_WORDS = {"template_ready": "the template is written and checked",
          "template_not_ready": "the template is written but not finished",
          "template_exists": "a template of that name already exists",
          "no_template_fits": "no template fits this MCP",
          "unsupported": "LOTR cannot set up this server yet",
          "plan_changed": "the server's answer changed, so nothing was written",
          "refused": "the target was refused",
          "unreachable": "the server could not be reached"}


def render(res):
    """Plain words for a person: what was found, what was written, what is left."""
    out = ["Onboarding %s: %s" % (res["name"], _WORDS.get(res["status"], res["status"]))]
    if res.get("archetype"):
        out.append("  archetype: %s (%d request%s sent)" % (
            res["archetype"], res["probe"]["requests"], "" if res["probe"]["requests"] == 1 else "s"))
    for e in res["probe"].get("evidence", [])[:6]:
        out.append("  saw: " + e)
    if res["probe"].get("note") and res["status"] in ("no_template_fits", "refused", "unreachable"):
        out.append("  " + res["probe"]["note"])
    if res.get("wrote"):
        out.append("  wrote: %s" % res["wrote"])
        out.append("  facts: %s%s" % (res["facts_file"], "" if not res["facts_problems"] else
                                      " (facts-check: %s)" % "; ".join(res["facts_problems"][:2])))
    for p in res.get("problems", [])[:8]:
        out.append("  left to do: " + p)
    for n in res.get("next", []):
        out.append("  next: " + n)
    return "\n".join(out) + "\n"


def build(home, name, target, *, net=None, force=False, today=None, probe_fn=None, expect=None):
    _check_name(name)
    if _unstorable(target):
        probe = {"kind": "url", "status": "refused", "best": None, "requests": 0,
                 "note": "the address is too long, or holds a space or a non-English character, so it cannot be "
                         "stored exactly as typed; nothing was sent"}
    else:
        probe = (probe_fn or onboard_probe.probe)(target, net=net)
    res = {"name": name, "status": probe["status"], "archetype": probe.get("best"), "wrote": None, "facts_file": None,
           "problems": [], "facts_problems": [], "next": [],
           "probe": {"best": probe.get("best"), "requests": probe.get("requests", 0), "evidence": probe.get("evidence", []),
                     "candidates": probe.get("candidates", []), "note": probe.get("note", ""),
                     "reason": probe.get("reason")}}
    if probe["status"] != "ok" or not probe.get("best"):
        res["status"] = probe["status"] if probe["status"] != "ok" else "no_template_fits"
        res["next"] = [probe.get("note") or onboard_probe.NO_FIT_NOTE]
        return res
    probe = _pinned(probe, target)
    if expect is not None and expect != "%s:%s" % (probe["best"], _scheme(probe["best"], probe.get("observed") or {})):
        res["status"], res["next"] = "plan_changed", [PHRASES["plan_changed"]]
        return res
    try:
        ct.get_template(home, name)
        exists = True
    except GatewayError as e:
        if e.code != "unknown_template":
            raise
        exists = False
    dest = Path(home) / "connections" / ("%s.json" % name)
    if (exists or dest.exists()) and not force:
        res["status"] = "template_exists"
        res["next"] = ["a template named %s already exists; use another name, or pass --force to replace your own copy" % name]
        return res
    tpl = fill_template(name, probe)
    blob = json.dumps(tpl)
    rule = secret_in(blob)
    if rule:
        res["status"], res["next"] = "refused", ["the draft held a credential-shaped string (%s) and was not written" % rule]
        return res
    atomic_write(dest, json.dumps(tpl, indent=2) + "\n", 0o644)
    res["wrote"] = str(dest)
    sheet = fact_sheet(name, probe, tpl, today or date.today().isoformat())
    fdest = Path(home) / "connections" / ("%s.facts.json" % name)
    atomic_write(fdest, json.dumps(sheet, indent=2) + "\n", 0o644)
    res["facts_file"] = str(fdest)
    chk = template_tool.check_file(name, home)
    res["problems"] = list(chk.get("problems", []))
    res["facts_problems"] = list(facts.check(sheet, tpl).get("problems", []))
    ready = bool(chk.get("ok"))
    res["status"] = "template_ready" if ready else "template_not_ready"
    res["next"] = _next(name, dest, res["problems"], ready)
    return res
