#!/usr/bin/env python3
"""gt_farm_egress.py -- what an agent engine may read, and what may leave with it (gt-farm agent mode, phase C).

Everything an agent reads from the workspace, or a command prints, goes to a third-party model. This module
is the one choke point for that traffic. Standard library only; gt_farm_send is imported lazily so the module
imports under a fake HOME.

    gt_farm_egress.py scan FILE [--engine NAME-or-local] [--workdir DIR] [--json]
    gt_farm_egress.py deny PATH
    gt_farm_egress.py policy BASE_URL [TOKEN ...]

Public functions:
    scrub_tool_result(text, engine, workdir=None) -> (clean_text, notes)
    deny_read(rel_path, extra_names=()) -> "" when readable, else a plain-language reason
    provider_family(base_url) -> "openrouter" | "unknown"
    engine_family(engine) -> the family of the host the requests reach (a lotr row: LOTR's pinned host); the host
        alone decides it, never the `provider` label
    provider_extras(engine) -> dict of extra request-body fields (ALWAYS_BLOCK plus data_policy tokens, per family)
    data_policy_summary(engine) -> list of plain sentences (who sees the code, what is enforced)
    plan_proxy(engine) -> True only for the local Claude-plan proxy (PROXY_URL), the one engine the https rule lets
        through to a host that is not listed

scan prints which lines WOULD be withheld (line number and rule, never a value). `--engine local` shows the
local-engine exemption; the default is a hosted engine.

Provider fields (PROVIDER_FIELDS). openrouter: provider.data_collection="deny" (documented provider
preference, "allow"|"deny") is VERIFIED from memory of OpenRouter's provider-routing docs; provider.zdr=true
(restrict to Zero Data Retention endpoints) is UNVERIFIED against live docs in this build (no network) --
check https://openrouter.ai/docs/features/provider-routing before relying on it. Unknown families get {}
and a plain warning that the policy is NOT enforced.

Exit codes: 0 nothing would be withheld (or deny: readable); 1 usage/IO error; 2 something would be
withheld (or deny: refused); 6 the secret scanner could not run (everything would be withheld, fail closed).
"""
import argparse
import fnmatch
import json
import os
import re
import sys
if os.path.dirname(os.path.abspath(__file__)) not in sys.path:   # a library load by path finds gt_farm_env
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm, core or gateway module
gt_farm_env.enter(__name__)  # a farm program closes its environment here (design 28 move 8); imported: no-op


HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

GT_VERSION = "0.21.5"

WITHHELD = "[withheld: looks like a secret]"
WITHHELD_ALL = "[withheld: the secret scan could not run, so this result was not released]"
INTERNAL_PH = "[internal-host]"
PRIVATE_PH = "[private-term]"

# Shapes the shared scanner may not cover (a header or an assignment in command output). Line-level, like the scanner.
# A run of name characters holding a keyword, then the assignment. Linear: a run is tried only from its start, and a
# lookahead plus back-reference takes it whole with no backtracking (a possessive quantifier needs Python 3.11).
_EXTRA_SECRET_RES = (
    ("bearer-token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{16,}", re.I)),
    ("credential-assignment", re.compile(
        r"(?i)(?<![\w.-])(?=[\w.-]*(?:api[_-]?key|secret|token|passw(?:or)?d|auth))(?=([\w.-]*))\1"
        r"\s*[:=]\s*[\"']?[A-Za-z0-9._~+/=-]{16,}")),
    ("private-key-block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
)
_PEM_BEGIN = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_PEM_END = re.compile(r"-----END [A-Z ]*PRIVATE KEY-----")

# ---- deny_read -------------------------------------------------------------------------------

_DENY_NAMES = (".env", ".env.*", "*.env", "*.pem", "*.key", "*.p12", "*.pfx", "*.keystore", "id_rsa*", "id_dsa*",
               "id_ecdsa*", "id_ed25519*", ".netrc", ".npmrc", ".pypirc", ".pgpass", "credentials", "credentials.*",
               "*credentials*.json", "service-account*.json", "secrets.*", "*.apikey", "*api_key*", "*apikey*",
               "farm-key*", "*farm*.key", "*farm*key*")
_DENY_DIRS = (".ssh", ".aws", ".gnupg", ".kube", ".docker")


def deny_read(rel_path, extra_names=()):
    """-> "" when the agent may read this path, else the plain-language reason it may not. The workspace layer
    calls this before it opens anything. `extra_names` are more fnmatch names (an engine's key_file basename)."""
    raw = str(rel_path or "")
    if not raw.strip():
        return "empty path"
    p = os.path.expanduser(raw).replace("\\", "/")
    norm = os.path.normpath(p).replace("\\", "/")
    parts = [x for x in norm.split("/") if x not in ("", ".")]
    low = [x.lower() for x in parts]
    home = os.path.expanduser("~").replace("\\", "/").rstrip("/")
    if home and len(home) > 1 and (norm == home + "/.claude" or norm.startswith(home + "/.claude/")):
        return "anything under ~/.claude is off limits (gt state, keys, settings)"
    if ".claude" in low and os.path.isabs(norm):
        return "anything under a .claude folder is off limits (gt state, keys, settings)"
    for d in _DENY_DIRS:
        if d in low[:-1] or (low and low[-1] == d):
            return "%s/ holds credentials" % d
    for i in range(len(low) - 1):
        if low[i] == ".git" and low[i + 1] == "config":
            return ".git/config can hold remote credentials"
    if len(low) >= 2 and low[-2] == ".git" and low[-1] == "config":
        return ".git/config can hold remote credentials"
    name = low[-1] if low else ""
    for pat in tuple(_DENY_NAMES) + tuple(str(x).lower() for x in extra_names or ()):
        if fnmatch.fnmatch(name, pat):
            return "%s looks like a credential or key file" % parts[-1]
    return ""


# ---- provider data policy --------------------------------------------------------------------

# family -> {policy token -> fields merged into the request body}. UNVERIFIED entries are marked in the module
# docstring; a family is inferred from the base_url host. Add a family here, never in code paths.
PROVIDER_FIELDS = {
    "openrouter": {
        "no-train": {"provider": {"data_collection": "deny"}},        # documented provider preference
        "zero-retention": {"provider": {"zdr": True}},                # UNVERIFIED field name
    },
}
FAMILY_HOSTS = {"openrouter.ai": "openrouter"}
# `block:<slug>+<slug>` token: providers the request must never be routed to. family -> body fields for a slug list.
# openrouter: provider.ignore (documented provider preference; takes provider slugs from GET /api/v1/providers).
BLOCK_FIELDS = {"openrouter": lambda slugs: {"provider": {"ignore": slugs}}}
BLOCK_PREFIX = "block:"
# family -> provider slugs EVERY request of that family is barred from, whatever the row says (a row's `block:` token
# adds to this list, never removes from it). Owner rule 2026-10-29: these nine OpenRouter providers never serve the
# farm's traffic (Alibaba Cloud Int., Baidu Qianfan, DeepSeek, Tencent Cloud, Z.ai, StreamLake, SiliconFlow, NovitaAI,
# GMICloud; slugs from GET https://openrouter.ai/api/v1/providers, checked 2026-10-29). Set in the OpenRouter account
# too; the request field is the layer that travels with the code.
ALWAYS_BLOCK = {"openrouter": ("alibaba", "baidu", "deepseek", "tencent", "z-ai", "streamlake", "siliconflow",
                               "novita", "gmicloud")}
TOKEN_TEXT = {"no-train": "your code is not used for training", "zero-retention": "the provider keeps no copy (zero data retention)"}


class BadDestination(ValueError):
    """A base_url that is not already canonical: the farm refuses to guess where it goes."""


_HOSTNAME_RE = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_QUAD_RE = re.compile(r"(?:25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])(?:\.(?:25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])){3}")


def real_destination(base_url):
    """-> {"scheme", "host", "port"}: where a request to `base_url` really connects, read with the parser the request
    itself uses (urllib.request.Request: scheme, then host[:port], unquoted; http.client's default ports). The ONLY way
    the farm learns a row's host: url_host, wire_hosts, is_local and the family all come from here.

    Raises BadDestination unless the address is already canonical, so the farm's reading and the socket's can never
    differ: it must be printable ASCII with no whitespace, control character, '%' or backslash; scheme http or https; no
    userinfo; a non-empty host without a trailing dot that is a DNS name, a dotted-quad IPv4 address or a bracketed IPv6
    address in its own canonical form (an integer, hex, octal or short IPv4 form that socket.inet_aton accepts is
    refused); a port, if any, of 1-65535."""
    import socket
    import urllib.request
    url = base_url if isinstance(base_url, str) else ""
    if not url:
        raise BadDestination("no base_url")
    if any(not (33 <= ord(c) <= 126) for c in url):
        raise BadDestination("the address holds whitespace, a control character or a non-ASCII character")
    if "%" in url or "\\" in url:
        raise BadDestination("the address holds '%' or a backslash (an encoded or ambiguous host)")
    try:
        req = urllib.request.Request(url)
    except ValueError as e:
        raise BadDestination("the address does not parse (%s)" % e)
    scheme, netloc = (req.type or "").lower(), req.host or ""
    if scheme not in ("http", "https"):
        raise BadDestination("the scheme is %r, not http or https" % scheme)
    if "@" in netloc:
        raise BadDestination("the address names a user (userinfo before the host)")
    if netloc.startswith("["):
        host, _, rest = netloc[1:].partition("]")
        port = rest[1:] if rest.startswith(":") else ("" if not rest else None)
    else:
        host, _, port = netloc.partition(":")
    if port is None or (port and not (port.isdigit() and 1 <= int(port) <= 65535)) or (netloc.endswith(":") and not port):
        raise BadDestination("the port is not a number from 1 to 65535")
    host = host.lower()
    if not host:
        raise BadDestination("the address has no host")
    if host.endswith("."):
        raise BadDestination("the host ends with a dot")
    if netloc.startswith("["):
        import ipaddress
        try:
            addr = ipaddress.IPv6Address(host)
            ok = str(addr) == host
            mapped = addr.ipv4_mapped is not None            # ::ffff:a.b.c.d in any spelling (Python 3.13 prints it dotted)
        except ValueError:
            ok, mapped = False, False
        if mapped:
            raise BadDestination("the host is an IPv4-mapped IPv6 address; write it as a.b.c.d")
        if not ok:
            raise BadDestination("the IPv6 address is not in its canonical form")
    else:
        try:
            socket.inet_aton(host)
            numeric = True
        except OSError:
            numeric = False
        if numeric and not _QUAD_RE.fullmatch(host):
            raise BadDestination("the host is an integer, hex, octal or short IPv4 form; write it as a.b.c.d")
        if not numeric and not _HOSTNAME_RE.fullmatch(host):
            raise BadDestination("the host is not a DNS name")
    return {"scheme": scheme, "host": host, "port": int(port) if port else (443 if scheme == "https" else 80)}


def _wire_errors():
    import urllib.error

    class WireRefused(urllib.error.URLError):
        """open_url refused the request before any connection (the gate, or a URL that is not the engine's address).
        A URLError, so every caller's existing 'nothing answered' path handles it: nothing was sent."""
        not_sent = False                 # F3: True when the refusal came before anything was sent
    return WireRefused


WireRefused = _wire_errors()


def _refused(why):
    """-> a WireRefused that says nothing was sent (the refusal came before any connection)."""
    e = WireRefused(why)
    e.not_sent = True
    return e


def farm_opener():
    """-> the ONE urllib opener behind open_url, assembled by hand with ONLY HTTPHandler, HTTPSHandler,
    HTTPDefaultErrorHandler, HTTPErrorProcessor and a redirect handler that follows nothing. No proxy handler (so no
    http_proxy/https_proxy variable or system proxy ever receives a request the gates judged; Python's no_proxy has no
    address ranges), no file, ftp, data or unknown-scheme handler, and a 3xx comes back as an HTTPError with its own
    code: the key header never goes to a target no gate has judged, and a redirect is never read as the engine's reply."""
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None                          # urllib then raises HTTPError(code) for the 3xx itself

    opener = urllib.request.OpenerDirector()
    for h in (urllib.request.HTTPHandler(), urllib.request.HTTPSHandler(), urllib.request.HTTPDefaultErrorHandler(),
              urllib.request.HTTPErrorProcessor(), _NoRedirect()):
        opener.add_handler(h)
    return opener


def open_url(engine, url, timeout, data=None, headers=None, method=None):
    """The ONLY way a farm module reaches a row's address (gt_farm_send._post_once, gt_farm_calibration.http_get_json,
    gt_farm_engines_check.get_code). It takes the URL as a STRING and builds the urllib Request itself, so no caller
    holds a Request it could re-point (req.host, req.type, set_proxy, a subclass whose full_url lies). Raises
    WireRefused, sending nothing, unless: the engine passes wire_refusal on the direct wire; `url` is a str whose
    scheme://authority is, through real_destination, the engine's own (scheme, host, port); and the built Request's
    actual (type, host), the pair urllib connects with, is that same destination with no proxy and no tunnel.
    Then opens it through farm_opener. A process that did not start through a farm entry point (gt_farm_env.enter) is
    refused first: an unclosed environment never sends (design 28 move 8b)."""
    import urllib.request
    if not gt_farm_env.closed():
        raise _refused(gt_farm_env.NOT_CLOSED)
    why = wire_refusal(engine, "direct")
    if why:
        raise _refused(why)
    if not isinstance(url, str):
        raise _refused("not sent: open_url takes the address as text, never a prepared request")
    name = (engine or {}).get("name") or "the engine"
    try:
        want = real_destination((engine or {}).get("base_url"))
        head = re.match(r"[^/]*//[^/?#]*", url)        # scheme://authority (a path may hold an encoded model id)
        got = real_destination(head.group(0) if head else "")
        req = urllib.request.Request(url, data=data, headers=dict(headers or {}), method=method)
        real = real_destination("%s://%s/" % (req.type, req.host))     # what urllib will connect to
    except (BadDestination, ValueError) as e:
        raise _refused("not sent: %s" % e)
    target = (want["scheme"], want["host"], want["port"])
    for d in (got, real):
        if (d["scheme"], d["host"], d["port"]) != target:
            raise _refused("not sent: %s://%s:%s is not %s's address" % (d["scheme"], d["host"], d["port"], name))
    if req.has_proxy() or getattr(req, "_tunnel_host", None):
        raise _refused("not sent: the request for %s would go through a proxy or tunnel" % name)
    return farm_opener().open(fullurl=req, timeout=timeout)


def destination_problem(base_url):
    """-> "" when real_destination accepts base_url, else why not."""
    try:
        real_destination(base_url)
        return ""
    except BadDestination as e:
        return str(e)


def url_host(url):
    """-> real_destination(url)'s host, or "" when the address is refused."""
    try:
        return real_destination(url)["host"]
    except BadDestination:
        return ""


def _bare_host(host):
    """-> a bare host from a registry list, through real_destination (https://HOST/), or "" when it is not canonical."""
    return url_host("https://%s/" % host) if isinstance(host, str) and host else ""


def provider_family(base_url):
    return _host_family(url_host(base_url))


def _host_family(host):
    """-> the family of exactly a FAMILY_HOSTS host, else "unknown" (exact, as the hosted allowlist is: a subdomain such
    as evil.openrouter.ai is not openrouter)."""
    return FAMILY_HOSTS.get(host or "", "unknown")


def _ascii_fold(text):
    """-> (folded, ok): NFKC-folded, lower-case, format characters (zero-width and soft hyphen) removed; ok is False
    when anything non-ASCII is left (a Cyrillic or other look-alike letter)."""
    import unicodedata
    t = "".join(c for c in unicodedata.normalize("NFKC", str(text or "")) if unicodedata.category(c) != "Cf")
    t = t.strip().lower()
    return t, all(ord(c) < 128 for c in t)


def wire_hosts(engine):
    """-> [host] the request of this engine actually reaches: for a `transport: lotr` row the host of the connection's
    registry base_url plus every host it may reach (gt_farm_hfscan.lotr_entry; [] when the registry cannot be read),
    each through real_destination; else
    real_destination of the row's base_url ([] when it is refused: such a row cannot send, wire_refusal). A lotr row is
    only ever sent through its connection (gt_farm_send.post refuses it), so the two never mix."""
    engine = engine or {}
    import gt_farm_hfscan as HF            # beside this module; a failed import raises rather than skip a gate
    if HF.is_lotr(engine):
        entry = HF.lotr_entry(engine) or {}
        hosts = [url_host(entry.get("base_url"))] + [_bare_host(h) for h in entry.get("hosts") or []]
        return [h for h in dict.fromkeys(hosts) if h]
    h = url_host(engine.get("base_url"))
    return [h] if h else []


def engine_family(engine):
    """The provider family of the host this engine's requests reach (wire_hosts), else "unknown". The host alone decides
    it: the free-text `provider` label is only the price and budget key and never names a family (design 28 §4a.2), so a
    row on another host labelled `openrouter` is "unknown", and wire_refusal's hosted allowlist refuses it."""
    hosts = wire_hosts(engine or {})
    return _host_family(hosts[0]) if hosts else "unknown"


# On this network: a dotted-quad IPv4 address on loopback (127/8), a private range (RFC 1918: 10/8, 172.16/12,
# 192.168/16) or link-local (169.254/16), or exactly localhost, or a name under .local or .localhost. Nothing else: a
# single-label or other special-use name can be completed by a resolver search domain into a public host.
LOCAL_NETS = ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16")


def local_host(host):
    """True for a host (as real_destination gives it) that is on this network (LOCAL_NETS, localhost, *.local,
    *.localhost)."""
    h = host or ""
    if h == "localhost" or h.endswith((".local", ".localhost")):
        return True
    if not _QUAD_RE.fullmatch(h):
        return False
    import ipaddress
    ip = ipaddress.IPv4Address(h)
    return any(ip in ipaddress.IPv4Network(n) for n in LOCAL_NETS)


def _truthy(v):
    return v is True or str(v or "").strip().lower() in ("yes", "y", "true", "on", "1")


def at_plan_proxy(engine):
    """True when this engine's requests reach the plan proxy's port on this machine (its base_url, or a lotr row's
    pinned one): what is sent there goes on to Anthropic."""
    engine = engine or {}
    import gt_farm_hfscan as HF
    url = (HF.lotr_entry(engine) or {}).get("base_url") if HF.is_lotr(engine) else engine.get("base_url")
    try:
        dest = real_destination(url)
    except BadDestination:
        return False
    host = dest["host"]
    return dest["port"] == real_destination(PROXY_URL)["port"] and \
        (host.startswith("127.") or host == "localhost" or host.endswith(".localhost"))


def is_local(engine):
    """True only when the row says local AND every host its requests reach (wire_hosts) is a local_host. A `local: yes`
    row on a public host, on a refused address, on the plan proxy's port (at_plan_proxy), or a lotr row whose pin
    cannot be read, is hosted: it gets the block list and the release gate. The one test egress,
    gt_farm_send.engine_from_row and the release gate share."""
    engine = engine or {}
    if not _truthy(engine.get("local")) or at_plan_proxy(engine):
        return False
    hosts = wire_hosts(engine)
    return bool(hosts) and all(local_host(h) for h in hosts)


def local_claim_problem(engine):
    """-> "" or the plain-words error for a row that says `local: yes` while its address is not on this machine (a
    company or internal domain such as db.corp.example, a private or ULA IPv6 address, a public host). is_local
    already treats that row as hosted; this only NAMES the mismatch so the owner can read it. It is display only:
    nothing here changes is_local or any send gate."""
    engine = engine or {}
    if not _truthy(engine.get("local")) or is_local(engine):
        return ""
    if at_plan_proxy(engine):
        return ("%s is marked local but its address is the Claude plan proxy, which sends on to Anthropic: gt treats "
                "it as hosted. Set local to no." % (engine.get("name") or "this engine"))
    try:
        hosts = wire_hosts(engine)
    except Exception:                                   # noqa: BLE001 -- an unreadable pin is still a mismatch
        hosts = []
    bad = [h for h in hosts if not local_host(h)] or hosts
    where = " (%s)" % ", ".join(bad[:3]) if bad else ""
    return ("%s is marked local but the address is not on this machine%s: gt treats it as hosted (block list and "
            "release gate apply). Use 127.0.0.1, localhost, a .local name or a private LAN address, or set local to no."
            % (engine.get("name") or "this engine", where))


# Model ids that are not a model: OpenRouter's auto router and a saved preset resolve server-side to any model, so no
# check of the id can see what serves the request.
ROUTER_MODEL_PREFIXES = ("openrouter/", "@preset/")


# THE ONE EXEMPTION (thin Claude-plan proxy, design r3 "Change A"): the local proxy that answers on the owner's own
# Claude plan. plan_proxy is the only test of it; nothing else about the hosted allowlist changes.
PROXY_URL = "http://127.0.0.1:8791/v1"
PROXY_HOSTS = ["127.0.0.1"]


def plan_proxy(engine):
    """True ONLY for the local plan proxy, with every one of these: the engine sends through LOTR (transport lotr); its
    base_url (the signed one) is exactly PROXY_URL; LOTR's registry pins its connection to exactly PROXY_URL with
    network.hosts exactly PROXY_HOSTS; `local` is not set (it stays hosted: the block list and the release gate apply);
    and its model is one of gt_farm_proxy_wire.MODELS, spelled exactly. Anything else, or anything unreadable: False.
    It decides two things: wire_refusal skips the https/listed-host rule for it (the lotr wire only), and
    reply_model_refusal asks that the served model be the one requested."""
    import gt_farm_hfscan as HF
    import gt_farm_proxy_wire as PW
    if not isinstance(engine, dict) or not HF.is_lotr(engine) or _truthy(engine.get("local")):
        return False
    model = engine.get("model")
    if engine.get("base_url") != PROXY_URL or not isinstance(model, str) or model not in PW.MODELS:
        return False
    entry = HF.lotr_entry(engine)
    return bool(entry) and entry["base_url"] == PROXY_URL and entry["hosts"] == PROXY_HOSTS


def plan_row(engine):
    """True only for a signed ChatGPT-plan row: api and the signed row's api are both exactly "chatgpt-plan" and the
    row names its model as non-empty text. Anything else, or anything unreadable: False. Never raises."""
    try:
        return (isinstance(engine, dict) and engine.get("api") == "chatgpt-plan"
                and isinstance(engine.get("manifest_row"), dict) and engine["manifest_row"].get("api") == "chatgpt-plan"
                and isinstance(engine.get("model"), str) and bool(engine["model"]))
    except Exception:                                    # noqa: BLE001
        return False


def reply_model_refusal(engine, model):
    """-> "" or why a REPLY must be thrown away. Only the plan proxy (plan_proxy) and a signed ChatGPT-plan row
    (plan_row) have the rule: the served model is the
    id requested, or that id with a -YYYYMMDD date (none named is a refusal too). The request was already made; a
    refused result is never used."""
    if plan_proxy(engine):
        import gt_farm_proxy_wire as PW
        if PW.served_ok(engine["model"], [model]):
            return ""
        return ("result refused: %s asked the plan proxy for %s and the reply says %r served it"
                % (engine.get("name") or "this engine", engine["model"], model))
    if plan_row(engine):
        import re
        if isinstance(model, str) and re.fullmatch(re.escape(engine["model"]) + r"(-[0-9]{8}|-[0-9]{4}-[0-9]{2}-[0-9]{2})?", model):
            return ""
        return ("result refused: %s asked the ChatGPT plan for %s and the reply says %r served it"
                % (engine.get("name") or "this engine", engine["model"], model))
    return ""


def wire_refusal(engine, wire):
    """-> "" or why NO request may leave for this engine on `wire` ("direct": gt_farm_send.post and every metadata GET;
    "lotr": gt_farm_send._send_lotr). The one gate at the place a request leaves the machine, from what the request
    actually is. No maker or host is barred by name (what a model may do is decided by its signed, calibrated row):
      * a direct row whose base_url real_destination refuses cannot send (never a guess at where it goes);
      * a lotr row is never sent on the direct wire, and on its own wire every pinned host must be canonical;
      * a router or preset model id (ROUTER_MODEL_PREFIXES) is refused: it can resolve to any model. So is a model id
        that cannot be read reliably (a non-ASCII character left after folding, or over 256 characters);
      * a hosted row names its model;
      * the hosted allowlist (design 28 §4a.1): a row that is not local (is_local) is sent only over https on port 443
        (or no port; gt_farm_hfscan.HTTPS_RE, the first-party rule) to an exact host that is a FAMILY_HOSTS host
        (openrouter.ai) or on the first-party list (gt_farm_hfscan.first_party_hosts: the configured vault's, else the
        shipped one). For a lotr row LOTR's registry pin must be such an address and every host the connection may
        reach must be allowed; a pin that cannot be read is refused. So no key or packet leaves for a non-local host
        in clear text or for a host nobody listed (a copy of an OpenRouter row with only base_url changed).
    One exemption from the last rule: the local plan proxy (plan_proxy), on the lotr wire only."""
    engine = engine or {}
    import gt_farm_hfscan as HF
    name = engine.get("name") or "this engine"
    if wire == "lotr" and plan_proxy(engine):
        return ""
    if HF.is_lotr(engine):
        if wire == "direct":
            return "%s is a lotr row: it is sent only through its LOTR connection, never to its base_url" % name
        entry = HF.lotr_entry(engine) or {}
        bad = ([entry["base_url"]] if entry and destination_problem(entry["base_url"]) else []) + \
            [h for h in entry.get("hosts") or [] if not _bare_host(h)]
        if bad:
            return "not sent: connection %s may reach %r, which is not a canonical address" % (engine.get("connection"), bad[0])
    else:
        why = destination_problem(engine.get("base_url"))
        if why:
            return "not sent: %s's base_url is refused (%s); write it as a plain http(s)://host[:port]/path" % (name, why)
    model = engine.get("model")
    if model is not None and not isinstance(model, str) and not is_local(engine):
        return "not sent: %s's model is a %s, not a model id; name the model as text" % (name, type(model).__name__)
    t, ok = _ascii_fold(model if isinstance(model, str) else "")
    if t.startswith(ROUTER_MODEL_PREFIXES) or "@preset/" in t:     # vendor/model@preset/x resolves server-side too
        return ("not sent: %s's model %s is a router or preset, which can resolve to any model; name the model itself"
                % (name, engine.get("model")))
    if not ok or len(t) > 256:
        return ("not sent: %s's model id cannot be read reliably (a look-alike letter, or over 256 characters); write "
                "it in plain letters" % name)
    if is_local(engine):
        return ""
    if not t:
        return ("not sent: %s names no model; a hosted provider would serve its account's default model, which can be "
                "any model. Name the model on the row" % name)
    return hosted_host_refusal(engine)


def allowed_hosts():
    """-> the exact hosts a hosted (non-local) row may be sent to: the FAMILY_HOSTS hosts (openrouter.ai) and the
    first-party list (gt_farm_hfscan.first_party_hosts, the configured vault's, else the shipped one). That list is
    session-writable, so a host line is policy, not enforcement (design 28 §4a.3, L-h)."""
    import gt_farm_hfscan as HF
    return set(FAMILY_HOSTS) | set(HF.first_party_hosts())


def hosted_host_refusal(engine):
    """-> "" or why a hosted row may not send (wire_refusal's allowlist; the caller has settled that the row is not
    local). A direct row: its base_url is https on 443 or no port (gt_farm_hfscan.https_host) at an allowed_hosts host.
    A lotr row: LOTR's registry pin (gt_farm_hfscan.lotr_pin: https on 443, the base_url host among network.hosts) and
    every host the connection may reach are allowed; no readable pin is a refusal."""
    import gt_farm_hfscan as HF
    name = engine.get("name") or "this engine"
    allowed = allowed_hosts()
    if HF.is_lotr(engine):
        pin = HF.lotr_pin(engine)
        if not pin:
            return ("not sent: %s is hosted and LOTR's registry has no https pin on port 443 for connection %s; a hosted "
                    "engine is sent only over https on port 443" % (name, engine.get("connection") or "(none)"))
        hosts = [pin["host"]] + list(pin["hosts"])
    else:
        host = HF.https_host(engine.get("base_url"))
        if not host or host != url_host(engine.get("base_url")):
            return ("not sent: %s is hosted and its base_url %s is not https on port 443; a hosted engine is sent only "
                    "over https on port 443, so no key or packet travels in clear text" % (name, engine.get("base_url")))
        hosts = [host]
    bad = [h for h in hosts if h not in allowed]
    if bad:
        return ("not sent: %s's requests reach %s, which is not openrouter.ai or a host on the first-party list "
                "(first-party-hosts.tsv in your configured vault); a hosted engine is sent only to a listed host"
                % (name, bad[0]))
    return ""


def block_slugs(engine):
    """-> the provider slugs this engine's requests are never routed to: the family's ALWAYS_BLOCK list, then the row's
    own `block:` slugs, in order, without repeats. [] for a local engine (is_local) or a family with no block field."""
    engine = engine or {}
    fam = engine_family(engine)
    if is_local(engine) or fam not in BLOCK_FIELDS:
        return []
    out = list(ALWAYS_BLOCK.get(fam, ()))
    for t in _tokens(engine):
        for x in (_block_slugs(t) if t.startswith(BLOCK_PREFIX) else ()):
            if x not in out:
                out.append(x)
    return out


def _tokens(engine):
    dp = (engine or {}).get("data_policy") or ""
    if isinstance(dp, (list, tuple, set)):
        items = [str(x) for x in dp]
    else:
        items = re.split(r"[,;\s|]+", str(dp))
    return [t.strip().lower() for t in items if t.strip()]


def _block_slugs(token):
    return [x for x in token[len(BLOCK_PREFIX):].split("+") if x]


EFFORTS = ("off", "none", "minimal", "low", "medium", "high", "xhigh", "max")      # OpenRouter's documented efforts; `off` sends reasoning.enabled=false, the rest reasoning.effort (kimi-k2.6, minimax-m3 and qwen3.5 work only with `none`, 2026-11-08 matrix)
# family -> request-body field for the engine row's `effort` column (how much hidden thinking the model does).
# openrouter: the unified `reasoning` object; off is {"enabled": false}. A model that cannot turn thinking off
# answers HTTP 400 ("Reasoning is mandatory"), so give that row `low`.
EFFORT_FIELDS = {"openrouter": lambda e: {"reasoning": {"enabled": False} if e == "off" else {"effort": e}}}


def effort_extras(engine):
    """Request-body fields for the row's `effort` column; {} for a local engine, a blank column or a family with no field."""
    e = str((engine or {}).get("effort") or "").strip().lower()
    if not e or is_local(engine):
        return {}
    fn = EFFORT_FIELDS.get(engine_family(engine))
    return fn(e) if fn else {}


def signed_effort(engine):
    """-> the effort a signed manifest row sends, read back from its signed extras (effort_extras, inverted).
    "" means there genuinely is no effort: no signed row, a local engine, no effort field for the family, extras None,
    or no effort-bearing key. None means present extras cannot be decoded exactly or an error occurred. Unrelated
    provider extras are ignored, and this never raises."""
    try:
        row = (engine or {}).get("manifest_row")
        if not isinstance(row, dict) or is_local(engine):
            return ""
        extras = row.get("extras")
        if extras is None:
            return ""
        if not isinstance(extras, dict):
            return None

        # Include every effort-bearing key used by any family so a second family's spelling cannot hide a conflict.
        bearing = {"reasoning", "reasoning_effort"}
        bearing.update(k for decoder in EFFORT_FIELDS.values() for e in EFFORTS for k in decoder(e))
        present = {k for k in bearing if k in extras}
        fn = EFFORT_FIELDS.get(engine_family(engine))
        if not fn:
            return None if present else ""
        if not present:
            return ""
        if len(present) != 1:
            return None

        def exact(got, want):
            if type(got) is not type(want):
                return False
            if isinstance(want, dict):
                return set(got) == set(want) and all(exact(got[k], v) for k, v in want.items())
            return got == want

        matches = []
        for e in EFFORTS:
            want = fn(e)
            if set(want) == present and all(exact(extras[k], v) for k, v in want.items()):
                matches.append(e)
        return matches[0] if len(matches) == 1 else None
    except Exception:                                    # noqa: BLE001 -- unreadable effort is always fail-closed
        return None


def provider_extras(engine):
    """Extra request-body fields for the engine: its family's ALWAYS_BLOCK list plus its data_policy tokens (a `block:`
    token's slugs join the always-blocked ones). {} for a local engine, or an unknown family with no tokens
    (data_policy_summary says so). The family is engine_family's (a lotr row: LOTR's pinned host). Fields merge with a
    one-level deep merge."""
    if not engine or is_local(engine):
        return {}
    fam = engine_family(engine)
    table = PROVIDER_FIELDS.get(fam, {})
    out = dict(effort_extras(engine))
    slugs = block_slugs(engine)
    for fields in [table.get(t) for t in _tokens(engine)] + [BLOCK_FIELDS[fam](slugs) if slugs else None]:
        for k, v in (fields or {}).items():
            if isinstance(v, dict):
                out.setdefault(k, {}).update(v)
            else:
                out[k] = v
    return out


def _summary_host(engine):
    """The host a summary names. A `transport: lotr` row sends through its LOTR connection, so the host is the one
    LOTR's registry pins for it (gt_farm_hfscan.lotr_pin), never the row's base_url (design 26 K8); an unreadable pin
    reads as an unknown host. Any other row: its base_url's host."""
    import gt_farm_hfscan as HF
    if HF.is_lotr(engine):
        try:
            pin = HF.lotr_pin(engine)
        except Exception:                  # noqa: BLE001 -- a summary never raises; unknown is the honest answer
            pin = None
        return pin["host"] if pin else "an unknown host"
    return url_host(engine.get("base_url")) or "an unknown host"


def data_policy_summary(engine):
    """-> list of plain sentences: who sees the code, what the row asks for, what is enforced. The host named is
    _summary_host's (a lotr row: the LOTR pin). Which fields are enforced follows provider_extras (engine_family, the
    same host), so the summary never claims a field the request does not carry."""
    engine = engine or {}
    host = _summary_host(engine)
    if is_local(engine):
        return ["Your code stays on your network: %s is a local engine (%s)." % (engine.get("name") or "this engine", host)]
    out = ["Your code will be sent to %s." % host]
    fam = engine_family(engine)
    always = list(ALWAYS_BLOCK.get(fam, ())) if fam in BLOCK_FIELDS else []
    if always:
        out.append("gt adds to every request to this provider: never routed to %s (gt's standing block list; a request "
                   "to the provider, gt cannot check that it honours it)." % ", ".join(always))
    toks = _tokens(engine)
    if not toks:
        out.append("This engine row asks for no data policy, so the provider's own terms apply%s."
                   % (" beyond that list" if always else ""))
        return out
    table = PROVIDER_FIELDS.get(fam, {})
    asked = ", ".join(toks)
    blocking = fam in BLOCK_FIELDS
    enforced = [t for t in toks if t in table or (blocking and t.startswith(BLOCK_PREFIX) and _block_slugs(t))]
    missing = [t for t in toks if t not in enforced]
    if fam == "unknown" or not enforced:
        out.append("This engine row asks for: %s. It is NOT enforced for this provider; only its own terms protect your code." % asked)
        return out
    out.append("This engine row asks for: %s. gt adds these to every request (a request to the provider; gt cannot check that the provider honours it): %s." % (
        asked, "; ".join("%s (%s)" % (t, TOKEN_TEXT.get(t) or "never routed to: %s" % ", ".join(_block_slugs(t))) for t in enforced)))
    if missing:
        out.append("Not enforced for this provider: %s." % ", ".join(missing))
    return out


# ---- scrubbing tool results ------------------------------------------------------------------

def _send():
    import gt_farm_send as S      # lazy: needs HOME-dependent config only when called
    return S


def _vault(S):
    try:
        return S.vault_path() or ""
    except (SystemExit, Exception):       # noqa: BLE001 -- no vault configured is a state, not an error
        return ""


def secret_lines(text, vault=""):
    """-> (set of 1-based line numbers that look like secrets, ok). ok False = the scanner could not run."""
    hits = set()
    ok = True
    try:
        S = _send()
        found, _why = S.secret_scanner(vault)
        if not found:
            ok = False
        else:
            gt_secrets, rules = found
            hits |= {h[0] for h in gt_secrets.scan_text(text, rules)}
    except Exception:                      # noqa: BLE001 -- a scan that fails is no scan
        ok = False
    lines = text.split("\n")
    in_pem = False
    for i, ln in enumerate(lines, 1):
        if in_pem:
            hits.add(i)
            if _PEM_END.search(ln):
                in_pem = False
            continue
        if _PEM_BEGIN.search(ln):
            hits.add(i)
            in_pem = not _PEM_END.search(ln)
            continue
        if any(rx.search(ln) for _n, rx in _EXTRA_SECRET_RES):
            hits.add(i)
    return hits, ok


def _rel_paths(text, workdir):
    if not workdir:
        return text, 0
    wd = os.path.abspath(workdir).rstrip("/\\")
    n = 0
    for base in {wd, os.path.realpath(wd)}:
        if len(base) > 1:
            text, k = re.subn(re.escape(base) + r"(?:[/\\]|(?=$|[^\w]))", "", text)
            n += k
    return text, n


def scrub_tool_result(text, engine, workdir=None):
    """-> (clean_text, notes). Hosted engine: secret lines withheld, workdir paths made relative, the release()
    path/project/loopback scrub applied, internal hostnames/IPs and forbidden terms replaced with placeholders
    (release() would REFUSE a packet; a tool result cannot be refused, so the offending text is withheld).
    Local engine (engine["local"]): exempt from the path/host scrub exactly as release() is, but secrets are
    still withheld (secret_refusal applies to every packet). Notes never contain a value."""
    notes = []
    text = "" if text is None else str(text)
    if not text:
        return text, notes
    S = None
    try:
        S = _send()
    except Exception:                      # noqa: BLE001
        pass
    vault = _vault(S) if S else ""
    hits, ok = secret_lines(text, vault)
    if not ok:
        return WITHHELD_ALL, ["secret scan could not run: whole result withheld"]
    if hits:
        lines = text.split("\n")
        out, prev = [], False
        for i, ln in enumerate(lines, 1):
            if i in hits:
                if not prev:
                    out.append(WITHHELD)
                prev = True
            else:
                out.append(ln)
                prev = False
        text = "\n".join(out)
        notes.append("withheld %d line(s) that looked like secrets" % len(hits))
    if (engine or {}).get("local"):
        return text, notes
    text, n = _rel_paths(text, workdir)
    if n:
        notes.append("made %d workspace path(s) relative" % n)
    if S is None:
        return WITHHELD_ALL, notes + ["farm scrub rules could not load: whole result withheld"]
    try:
        text, counts, _restore = S.scrub_text(text, vault)
        if any(counts.values()):
            notes.append("scrubbed " + ", ".join("%d %s" % (v, k) for k, v in counts.items() if v))
        names = S.internal_names(text)
        for nm in sorted(names, key=len, reverse=True):
            text = re.sub(re.escape(nm), INTERNAL_PH, text, flags=re.I)
        if names:
            notes.append("replaced %d internal host name(s)/address(es)" % len(names))
        left = [t for t in S.forbidden_terms(vault) if t in text.lower()]
        for t in left:
            text = re.sub(re.escape(t), PRIVATE_PH, text, flags=re.I)
        if left:
            notes.append("replaced %d private term(s)" % len(left))
    except Exception:                      # noqa: BLE001 -- fail closed: a scrub that breaks releases nothing
        return WITHHELD_ALL, notes + ["farm scrub failed: whole result withheld"]
    return text, notes


# ---- CLI -------------------------------------------------------------------------------------

def _cmd_scan(a):
    try:
        with open(a.file, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError as e:
        print("cannot read %s: %s" % (a.file, e.strerror or type(e).__name__), file=sys.stderr)
        return 1
    engine = {"name": a.engine, "local": a.engine == "local"}
    S = _send()
    hits, ok = secret_lines(text, _vault(S))
    clean, notes = scrub_tool_result(text, engine, a.workdir)
    changed = clean != text
    if a.json:
        print(json.dumps({"scanner_ran": ok, "secret_lines": sorted(hits), "notes": notes, "changed": changed}))
    else:
        if not ok:
            print("secret scan could not run: the whole result would be withheld")
        for n in sorted(hits):
            print("line %d: would be withheld (looks like a secret)" % n)
        for n in notes:
            print("note: " + n)
        if not changed:
            print("nothing would be withheld")
    return 6 if not ok else (2 if changed else 0)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gt_farm_egress.py", description="egress checks for farm agent mode")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan")
    s.add_argument("file")
    s.add_argument("--engine", default="hosted")
    s.add_argument("--workdir")
    s.add_argument("--json", action="store_true")
    d = sub.add_parser("deny")
    d.add_argument("path")
    p = sub.add_parser("policy")
    p.add_argument("base_url")
    p.add_argument("tokens", nargs="*")
    a = ap.parse_args(argv)
    if a.cmd == "scan":
        return _cmd_scan(a)
    if a.cmd == "deny":
        why = deny_read(a.path)
        print(("refused: " + why) if why else "readable")
        return 2 if why else 0
    eng = {"name": "engine", "base_url": a.base_url, "data_policy": ",".join(a.tokens)}
    print("\n".join(data_policy_summary(eng)))
    print("extra request fields: " + json.dumps(provider_extras(eng)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
