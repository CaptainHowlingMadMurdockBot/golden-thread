"""`lotr onboard`, step 1: which connection template fits this MCP? (gt-lotr 0.5.1, plan phase 37)

    probe(target, net=None, deadline_s=15) -> {"kind", "status", "best", "candidates", "observed", "requests",
                                               "evidence", "note", "reason"}

`target` is a hosted MCP URL, or a launcher line (`npx ...`, `uvx ...`, `docker run ...`) or a binary download
URL. The answer names one of the nine template archetypes (`lotr template guide`) with the evidence, or says
why not -- never a guess.

  * NO CREDENTIAL of any kind is sent, and the probe has no way to read one. Setup's own test checks a key.
  * A HOSTED server is classified from what it answers. The OAuth half is `oauth.discover`, so the probe and the
    sign-in cannot disagree. POST initialize, then:
      2xx JSON-RPC       discover(direct=True): nothing published              -> mcp-http-key, scheme none
                                                sign-in metadata               -> mcp-oauth-preregistered
      401 or 403         discover(direct=False): registration and S256         -> mcp-oauth
                                                 either one missing            -> mcp-oauth-preregistered
                                                 no OAuth metadata (any 403), Bearer or no challenge
                                                                               -> mcp-http-key, scheme bearer
                                                 the same, another scheme      -> unsupported, other-scheme
      either             metadata that disagrees or cannot be read, or a
                         device-code-only server                               -> unsupported
      anything else      GET text/event-stream with an `endpoint` event        -> sse-bridge, else
                                                                                  unsupported, not-mcp
      any other failure                                                        -> refused or unreachable, never a key
  * Bounds: at most MAX_REQUESTS fetches (one POST), repeats answered from memory, all under one deadline.
  * A PACKAGE is classified from the launcher and the package NAME alone. Nothing is started, installed or
    fetched: the first run of a package is `lotr setup`, in the user's own terminal.

Every request goes through oauth.fetch, so the owner's network policy applies: https only (plain http only to
a loopback host the owner allowed), no private, link-local or metadata address, no proxy, no cookies, only
same-origin redirects of a GET, bounded size and time. The result holds status codes and header NAMES, never a
header value or a body, and never a credential-shaped string from the caller's input. What it does carry from a
server is cut and cleaned: advertised scopes, and the two sign-in host names when they are plain host names.
"""
import json
import re
import shlex
import time
import urllib.parse

from . import oauth, shaping
from .errors import GatewayError

MAX_REQUESTS = 6
DEADLINE_S = 15
SSE_TIMEOUT_S = 3
MAX_SCOPES = 20

NO_FIT_NOTE = ("No MCP answer was found. If this is a REST API, fill the http-rest archetype from its "
               "documentation (lotr template new NAME --archetype http-rest). For a program, name the launcher: "
               "npx, uvx, docker run, or a binary download URL.")

UNSUPPORTED_NOTES = {
    "oauth-mismatch": "The server's sign-in details do not agree with each other, so LOTR will not use them.",
    "oauth-unreadable": "The server says it uses a browser sign-in, but its sign-in details could not be read.",
    "device-only": "This service signs in only with a device code. LOTR cannot do that yet.",
    "other-scheme": "This server wants a kind of key LOTR cannot send yet (a named header or a password).",
    "not-mcp": NO_FIT_NOTE,
}
# oauth.discover's codes. oauth_insecure_url is here because the address typed by the person is checked before
# anything is sent, so inside discover it can only be an address the server's own documents name.
_MISMATCH = ("oauth_resource_mismatch", "oauth_issuer_mismatch", "oauth_discovery_cross_origin", "oauth_bad_metadata",
             "oauth_pkce_unsupported", "oauth_as_not_listed", "oauth_insecure_url")
_NO_OAUTH = ("oauth_discovery_failed", "oauth_probe_failed", "oauth_bad_response")
_OPEN = ("oauth_not_required", "oauth_probe_failed", "oauth_bad_response")
_PARAM_NAMES = ("error", "error_description", "realm", "resource_metadata", "scope")

_SHELL = re.compile(r"[;|&<>$`\n\r(){}\\]")
_NPM = re.compile(r"^(@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*(@[A-Za-z0-9._^~<>=*+-]+)?$")
_UVX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*((==|@)[A-Za-z0-9.+!_-]+)?$")
_IMAGE = re.compile(r"^[a-z0-9][a-z0-9._/-]*(:[A-Za-z0-9._-]+)?(@sha256:[0-9a-f]{64})?$")
_BINARY_EXT = (".tar.gz", ".tgz", ".zip", ".exe", ".bin", ".tar.xz", ".tar.bz2", ".gz")
_BIN_VERSIONED = re.compile(r"(/releases/download/|/v?\d+(\.\d+)+[/._-])")
_DOCKER_VALUE_FLAGS = {"-e", "--env", "-v", "--volume", "--name", "-p", "--publish", "--network", "-w", "--workdir",
                       "-u", "--user", "--entrypoint", "--mount", "--platform", "--env-file", "-l", "--label"}


def _result(kind, status="ok", best=None, candidates=None, observed=None, requests=0, evidence=None, note="",
            reason=None):
    return {"kind": kind, "status": status, "best": best, "candidates": candidates or [],
            "observed": observed or {}, "requests": requests, "evidence": evidence or [], "note": note,
            "reason": reason}


def _candidate(archetype, confidence, state, evidence):
    return {"archetype": archetype, "confidence": confidence, "state": state, "evidence": list(evidence)}


def _refused(kind, why):
    return _result(kind, status="refused", note=why)


# -- packages ----------------------------------------------------------------------------------

def _package(spec):
    """-> result for a launcher line or a binary URL, from the text alone. Nothing is run."""
    if _SHELL.search(spec):
        return _result("package", "no_template_fits", note="shell syntax is not accepted. " + NO_FIT_NOTE)
    try:
        tokens = shlex.split(spec)
    except ValueError:
        return _result("package", "no_template_fits", note=NO_FIT_NOTE)
    if not tokens:
        return _result("package", "no_template_fits", note=NO_FIT_NOTE)
    head = tokens[0]
    if head == "npx":
        rest = [t for t in tokens[1:] if not t.startswith("-")]
        pkg = rest[0] if rest else None
        if pkg and _NPM.match(pkg):
            pinned = bool(re.search(r"(?<=.)@[^@/]+$", pkg))
            return _stdio("stdio-npx", "npx", pkg, pinned)
    elif head == "uvx":
        toks = tokens[1:]
        if "--from" in toks and toks.index("--from") + 1 < len(toks):
            pkg = toks[toks.index("--from") + 1]
        else:
            rest = [t for t in toks if not t.startswith("-")]
            pkg = rest[0] if rest else None
        if pkg and _UVX.match(pkg):
            return _stdio("stdio-uvx", "uvx", pkg, bool(re.search(r"(==|@)", pkg)))
    elif head == "docker" and len(tokens) > 2 and tokens[1] == "run":
        toks, i, image = tokens[2:], 0, None
        while i < len(toks):
            t = toks[i]
            if t in _DOCKER_VALUE_FLAGS:
                i += 2
                continue
            if t.startswith("-"):
                i += 1
                continue
            image = t
            break
        if image and _IMAGE.match(image):
            tag = image.split("@sha256:")[0].rpartition(":")[2] if re.search(r":[^/]+$", image.split("@sha256:")[0]) else ""
            pinned = "@sha256:" in image or bool(tag and tag != "latest")
            return _stdio("stdio-docker", "docker", image, pinned)
    elif len(tokens) == 1 and re.match(r"^https://", head, re.I):
        parts = urllib.parse.urlsplit(head)
        path = parts.path.lower()
        if any(path.endswith(e) for e in _BINARY_EXT) and not (parts.username or parts.password):
            obs = {"command": "download", "package": None, "pinned": bool(_BIN_VERSIONED.search(parts.path)),
                   "hosts": [parts.hostname or ""], "url": oauth.safe_url(head)}
            return _result("package", "ok", "stdio-binary", [
                _candidate("stdio-binary", "strong", "unverified",
                           ["a release-style download URL ending in " + next(e for e in _BINARY_EXT if path.endswith(e)),
                            "not started, not downloaded"])], obs)
    return _result("package", "no_template_fits", note=NO_FIT_NOTE)


def _stdio(archetype, command, pkg, pinned):
    obs = {"command": command, "package": pkg, "pinned": pinned}
    ev = ["launcher %s with package %s" % (command, pkg), "pinned: %s" % ("yes" if pinned else "no"),
          "not started, not downloaded, not installed"]
    return _result("package", "ok", archetype, [_candidate(archetype, "strong", "unverified", ev)], obs)


# -- hosted servers ----------------------------------------------------------------------------

class _Run:
    """Counts fetches, remembers each answer, shares one deadline and keeps the evidence. Never stores a
    header value."""

    def __init__(self, net, deadline_s):
        self.net, self.n, self.evidence = net, 0, []
        self.deadline = time.monotonic() + deadline_s
        self.memo = {}
        self.prm_answered = False                        # a protected-resource document answered 200

    def left(self):
        return self.deadline - time.monotonic()

    def fetch(self, url, what, **kw):
        key = (kw.get("method", "GET"), url, kw.get("body"))
        if key in self.memo:
            return self.memo[key]
        if self.n >= MAX_REQUESTS:
            raise GatewayError("probe_limit", "the probe's request limit was reached")
        left = self.left()
        if left <= 0:
            raise GatewayError("unreachable", "the probe ran out of time")
        self.n += 1
        kw["timeout"] = min(left, kw.get("timeout", left))
        resp = self.memo[key] = oauth.fetch(url, self.net, what=what, **kw)
        return resp

    def as_fetcher(self):
        """oauth.discover's `fetcher(url, net, **kw)`, held to this run's policy, count, memory and deadline."""
        def fetcher(url, _net, *, what="URL", **kw):
            seen = (kw.get("method", "GET"), url, kw.get("body")) in self.memo
            resp = self.fetch(url, what, **kw)
            if not seen:
                self.note("GET %s: HTTP %d" % (what.replace(" URL", ""), resp.status))
            if what in oauth.METADATA_WHATS:
                self.prm_answered = self.prm_answered or resp.status == 200
            return resp
        return fetcher

    def discover(self, url, direct):
        return oauth.discover(url, self.net, fetcher=self.as_fetcher(), direct=direct)

    def note(self, text):
        self.evidence.append(text)


def _is_jsonrpc(resp):
    """True when the body is a JSON-RPC message (plain JSON or the data: lines of an event stream)."""
    text = resp.body.decode("utf-8", errors="replace")
    blobs = [text]
    if "data:" in text:
        blobs = ["\n".join(l[5:].lstrip() for l in blk.splitlines() if l.startswith("data:"))
                 for blk in text.split("\n\n")]
    for b in blobs:
        try:
            doc = json.loads(b)
        except (ValueError, RecursionError):
            continue
        if isinstance(doc, dict) and doc.get("jsonrpc") == "2.0" and ("result" in doc or "error" in doc):
            return True
    return False


def _names(resp):
    seen = []
    for k, _v in resp.headers:
        k = oauth.clean(k, 40)
        if k not in seen:
            seen.append(k)
    return ", ".join(seen[:20]) or "none"


def _challenge_scheme(values):
    """-> "bearer" when a Bearer challenge is offered, "unstated" when there is no challenge, else "other".
    Quoted strings are blanked first, so a realm that mentions Bearer is not an offer of it. An unterminated
    quote is taken to the end, which also keeps the match linear on a hostile header."""
    bare = [re.sub(r'"(?:[^"\\]|\\.)*(?:"|\\?\Z)', '""', v, flags=re.S).strip() for v in values]
    if any(re.search(r"(?:^|,)\s*Bearer(?=\s|,|$)", v, re.I) for v in bare):
        return "bearer"
    return "other" if any(bare) else "unstated"


def _plain_host(url):
    """The host of a server-named URL, only when it is a plain host name or IPv4 address; else None."""
    host = (urllib.parse.urlsplit(url).hostname or "") if isinstance(url, str) else ""
    return host if len(host) <= 253 and oauth._METADATA_HOST.match(host) else None


def _found(run, obs, archetype, confidence, state, why):
    evidence = list(run.evidence) + why
    return _result("url", "ok", archetype, [_candidate(archetype, confidence, state, evidence)],
                   obs, run.n, run.evidence)


def _unsupported(run, obs, reason):
    return _result("url", "unsupported", observed=obs, requests=run.n, evidence=run.evidence,
                   note=UNSUPPORTED_NOTES[reason], reason=reason)


def _refusal_reason(run, code, named):
    """The `unsupported` reason for a code oauth.discover raised, or None."""
    if code == "oauth_device_only":
        return "device-only"
    if code in _MISMATCH:
        return "oauth-mismatch"
    if code == "oauth_discovery_failed" and (named or run.prm_answered):
        return "oauth-unreadable"
    if code == "oauth_bad_response" and named:
        return "oauth-unreadable"
    return None


def _oauth_found(run, obs, disc, preregistered_because=None):
    reg = bool(disc["registration_endpoint"])
    pkce = not disc["pkce_unadvertised"]
    obs["scopes"] = [oauth.clean(s, 80) for s in (disc["scopes"] or [])[:MAX_SCOPES]]
    obs["registration_endpoint"] = reg
    obs["pkce"] = pkce
    obs["auth_host"] = _plain_host(disc["authorization_endpoint"])
    obs["issuer_host"] = _plain_host(disc["issuer"])
    why = preregistered_because
    if why is None and not reg:
        why = "the authorization server advertises no registration endpoint: an OAuth app must be created first"
    if why is None and not pkce:
        why = "the authorization server advertises no PKCE method: an OAuth app you created is needed"
    arche = "mcp-oauth-preregistered" if why else "mcp-oauth"
    return _found(run, obs, arche, "strong", "self-verified", [
        "no credential was sent",
        why or "the authorization server advertises a registration endpoint and PKCE S256"])


def _answered_open(run, url, obs):
    """A JSON-RPC answer with no credential. Some servers answer so and challenge only a tool call; those
    publish sign-in metadata, so it is looked for before the server is called open."""
    try:
        disc = run.discover(url, direct=True)
    except GatewayError as e:
        if e.code in _OPEN:
            obs["auth_scheme"] = "none"
            return _found(run, obs, "mcp-http-key", "strong", "self-verified",
                          ["answered a JSON-RPC initialize with no credential: auth_scheme none"])
        reason = _refusal_reason(run, e.code, False)
        if reason:
            return _unsupported(run, obs, reason)
        raise
    return _oauth_found(run, obs, disc,
                        "it answers with no credential but publishes sign-in metadata: an OAuth app must be created first")


def _challenged(run, url, r1, obs):
    values = r1.header("WWW-Authenticate")
    params = oauth.parse_www_authenticate(values)
    scheme = _challenge_scheme(values)
    if scheme != "other":
        obs["challenge"] = scheme
    run.note("challenge parameters: " + (", ".join(n for n in _PARAM_NAMES if n in params) or "none"))
    try:
        disc = run.discover(url, direct=False)
    except GatewayError as e:
        reason = _refusal_reason(run, e.code, bool(params.get("resource_metadata")))
        if reason:
            return _unsupported(run, obs, reason)
        if e.code not in _NO_OAUTH:
            raise
        if scheme == "other":
            return _unsupported(run, obs, "other-scheme")
        obs["auth_scheme"] = "bearer"
        if scheme == "bearer":
            return _found(run, obs, "mcp-http-key", "strong", "self-verified",
                          ["a Bearer challenge and no OAuth sign-in: a key-style server; no credential was sent"])
        return _found(run, obs, "mcp-http-key", "weak", "unverified",
                      ["the server did not say how it takes a key; Bearer is assumed; no credential was sent"])
    return _oauth_found(run, obs, disc)


def _sse_or_nothing(run, url, parts, obs):
    """The POST was not an MCP answer. A legacy HTTP+SSE server answers the POST with 404/405 and streams
    an `endpoint` event to a GET."""
    ev = []
    full_wait = run.left() >= SSE_TIMEOUT_S
    try:
        r2 = run.fetch(url, "MCP endpoint", headers={"Accept": "text/event-stream"}, timeout=SSE_TIMEOUT_S, max_bytes=4096)
        stream = "event-stream" in (r2.header("Content-Type") or [""])[0].lower()
        run.note("GET with Accept text/event-stream: HTTP %d, %s" % (r2.status, "an event stream" if stream else "not an event stream"))
        text = r2.body.decode("utf-8", errors="replace")
        if r2.status == 200 and stream and re.search(r"(^|\n)event:\s*endpoint\b", text):
            return _found(run, obs, "sse-bridge", "strong", "self-verified",
                          ["the stream announced an endpoint event: legacy HTTP+SSE"])
    except GatewayError as e:
        if e.code == "unreachable" and not full_wait:
            raise                                        # the deadline, not the server's answer
        if e.code == "unreachable" and parts.path.rstrip("/").endswith("/sse"):
            ev.append("the GET was held open past %d s on a path ending in /sse: consistent with a legacy SSE stream, "
                      "not confirmed" % SSE_TIMEOUT_S)
            return _found(run, obs, "sse-bridge", "weak", "unverified", ev)
        run.note("the GET failed (%s)" % e.code)
    return _unsupported(run, obs, "not-mcp")


def _probe_url(url, net, deadline_s):
    parts = urllib.parse.urlsplit(url)
    run = _Run(net, deadline_s)
    obs = {"url": oauth.safe_url(url),
           "hosts": [parts.hostname + (":%d" % parts.port if parts.port else "")] if parts.hostname else []}
    answered = False
    try:
        r1 = run.fetch(url, "MCP endpoint", method="POST", body=oauth._initialize_probe(),
                       headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
                       max_bytes=oauth.MAX_PROBE_BYTES)
        answered = True
        run.note("POST initialize with no credential: HTTP %d; response headers: %s" % (r1.status, _names(r1)))
        if 200 <= r1.status < 300 and _is_jsonrpc(r1):
            return _answered_open(run, url, obs)
        if r1.status in (401, 403):
            return _challenged(run, url, r1, obs)
        return _sse_or_nothing(run, url, parts, obs)
    except GatewayError as e:
        return _gateway_failure(e, run, answered)
    except Exception as e:                                # noqa: BLE001 - hostile input never crashes the probe
        return _result("url", "refused", requests=run.n, evidence=run.evidence,
                       note="the server's answer could not be checked (%s)" % type(e).__name__)


def _gateway_failure(e, run, answered):
    """After the first answer a message may quote an address the SERVER chose, so only the code is kept."""
    if e.code == "unreachable":
        why = "a later request got no answer" if answered else oauth.clean_line(e.message, 120)
        return _result("url", "unreachable", requests=run.n, evidence=run.evidence,
                       note="the server could not be reached (%s)" % why)
    why = e.code if answered else "%s: %s" % (e.code, oauth.clean_line(e.message, 160))
    return _result("url", "refused", requests=run.n, evidence=run.evidence,
                   note="refused by the network policy or the connection checks (%s)" % why)


# -- entry point -------------------------------------------------------------------------------

def probe(target, *, net=None, deadline_s=DEADLINE_S):
    """Classify `target`. Never raises for a bad target; never returns a credential-shaped string."""
    spec = target.strip() if isinstance(target, str) else ""
    if not spec:
        return _result("package", "no_template_fits", note=NO_FIT_NOTE)
    if shaping.scan_credentials(spec):
        return _refused("package", "the text looks like a credential and was not used; a credential is never part of a target")
    net = net or oauth.NetPolicy()
    if re.match(r"^https?://", spec, re.I):
        try:
            u = urllib.parse.urlsplit(spec)
            u.port                                                    # noqa: B018 (ValueError on a bad port)
        except ValueError:
            return _refused("url", "the address is not a valid URL")
        if u.username or u.password:
            return _refused("url", "the address carries a user name or password; none is accepted")
        path = u.path.lower()
        if len(spec.split()) == 1 and any(path.endswith(e) for e in _BINARY_EXT):
            return _package(spec)
        try:
            net.check_url(spec, "MCP endpoint")
        except GatewayError as e:
            return _refused("url", "%s: %s" % (e.code, oauth.clean(e.message, 160)))
        return _probe_url(spec, net, deadline_s)
    if re.match(r"^[a-z][a-z0-9+.-]*://", spec, re.I):
        return _result("url", "no_template_fits", note="only http(s) addresses are probed. " + NO_FIT_NOTE)
    return _package(spec)
