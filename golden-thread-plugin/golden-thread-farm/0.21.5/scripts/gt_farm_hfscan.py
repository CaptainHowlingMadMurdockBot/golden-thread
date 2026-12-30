#!/usr/bin/env python3
"""gt_farm_hfscan: the Hugging Face security-scan gate for engine rows (owner rule 2026-11-08: every model the
farm uses comes from Hugging Face and its repo shows a clean security scan).

The scan is a read-only GET of https://huggingface.co/api/models/<repo>?securityStatus=true. Clean means
securityRepoStatus.scansDone is true AND filesWithIssues is empty. The scan covers the ORIGINAL repo, not a served
quantisation or a provider's build. Results are cached in ~/.claude/golden-thread/farm/engine-hfscan.json by repo
for 7 days; a failed fetch never overwrites a good entry.

  gt_farm_hfscan.py ENGINE... --vault V [--refresh]     (ENGINE = a services-table row name)
  gt_farm_hfscan.py --all --vault V [--refresh]

FIRST-PARTY ENGINES (ADR-49, owner rulings 2026-11-14). A US company serving its OWN model from its own US-hosted API
(Google Gemini, OpenAI) publishes no weights, so there is nothing to scan: the file scan is replaced by a PROVENANCE
check, and that is all it is. It clears where the model comes from, never its files; the words are always
"first-party (provenance only, no file scan)", never "scanned" or "clean". An engine is first-party only when ALL hold:
  * its row's `origin` names a maker on the owner's first-party list (the list's maker column, lower-cased: google),
  * its row has NO hf_repo (a row with one is open weights, and the scan rules),
  * it is not a local engine,
  * its host is https (port 443 or none, no userinfo, query or fragment) and EXACTLY one of that maker's listed hosts:
    for a `transport: lotr` row the host LOTR's registry pins (and every host the connection may reach), never the row.
Anything else (an unknown origin, another maker's host, plain http, a suffix or prefix trick, a redirect-looking
address) is not first-party and falls back to the normal rule: a named repo with a clean scan, or no send. No wildcard
matching: a list line that is not a bare host name grants nothing. The list is `<vault>/first-party-hosts.tsv` of the
CONFIGURED vault (~/.claude/vault-config.json `vault_path`, gt_farm_levels.configured_vault; never a caller's --vault or
$GT_VAULT) when it exists (the owner's, replacing the shipped one whole), else templates/first-party-hosts.tsv; nothing in
a service row can add a host. The same list is the hosted allowlist of gt_farm_egress.wire_refusal. A first-party pass is recorded in engine-hfscan.json under "first-party:<engine>" (state first-party,
maker, host); that record is information only and never grants the exemption (it is recomputed on every send).
"""
import argparse
import datetime
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm, core or gateway module
gt_farm_env.enter(__name__)  # a farm program closes its environment here (design 28 move 8); imported: no-op

TTL_DAYS = 7
URL = "https://huggingface.co/api/models/%s?securityStatus=true"
STATES = ("clean", "issues", "unscanned", "not-found", "error")


def path():
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "farm", "engine-hfscan.json")


def load():
    try:
        with open(path(), encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(d):
    """Atomic, through gt_farm_send._write_private (an O_EXCL|O_NOFOLLOW temp file at mode 600): a link planted at the
    temp name is never written through."""
    import gt_farm_send as F                    # lazy: gt_farm_send imports this module
    F._write_private(path(), d)


def _stamp(now):
    return now.strftime("%Y-%m-%dT%H:%M:%S")


def _fresh(entry, now):
    try:
        at = datetime.datetime.strptime(entry["at"], "%Y-%m-%dT%H:%M:%S")
    except (KeyError, TypeError, ValueError):
        return False
    return datetime.timedelta(0) <= now - at < datetime.timedelta(days=TTL_DAYS)


def fetch_live(repo):
    """-> (http status, parsed json or None). Network failure raises OSError."""
    req = urllib.request.Request(URL % urllib.parse.quote(repo, safe="/"), headers={"User-Agent": "gt-farm-hfscan"})
    try:
        # no proxy handler: an address is reached directly, never through a proxy the environment names (move 8b)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(fullurl=req, timeout=20) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, None
    except ValueError as e:
        raise OSError(str(e))


def classify(status, data):
    if status == 404:
        return "not-found", []
    if status != 200 or not isinstance(data, dict):
        return "error", []
    s = data.get("securityRepoStatus")
    s = s if isinstance(s, dict) else {}
    issues = s.get("filesWithIssues") or []
    issues = [i if isinstance(i, str) else (i.get("path") or i.get("file") or str(i)) if isinstance(i, dict) else str(i) for i in issues]
    if issues:
        return "issues", issues
    return ("clean" if s.get("scansDone") is True else "unscanned"), []


def cached(repo, now=None):
    """-> the cache entry for repo when fresh, else None. Never fetches."""
    e = load().get(repo)
    now = now or datetime.datetime.now()
    return e if isinstance(e, dict) and e.get("state") in STATES and _fresh(e, now) else None


def check(repo, now=None, fetch=None, refresh=False):
    """-> {"repo","state","files_with_issues","at"}. Uses a fresh cache entry; fetches live only when there is none
    (or refresh). `fetch(repo) -> (status, data)` may be injected. A failed fetch (state error) is returned but
    never written over a good cache entry."""
    now = now or datetime.datetime.now()
    d = load()
    old = d.get(repo) if isinstance(d.get(repo), dict) else None
    if old and not refresh and old.get("state") in STATES and _fresh(old, now):
        return {"repo": repo, "state": old["state"], "files_with_issues": list(old.get("files_with_issues") or []), "at": old["at"]}
    try:
        status, data = (fetch or fetch_live)(repo)
        state, issues = classify(status, data)
    except Exception:                                      # noqa: BLE001  any failure is state error
        state, issues = "error", []
    res = {"repo": repo, "state": state, "files_with_issues": issues, "at": _stamp(now)}
    if state == "error" and old and old.get("state") in STATES:
        return res
    try:
        d[repo] = res
        _write(d)
    except OSError:
        pass
    return res


FIRST_PARTY_FILE = "first-party-hosts.tsv"
FIRST_PARTY = "first-party"
PROVENANCE_WORDS = "first-party (provenance only, no file scan)"
RECORD_PREFIX = "first-party:"                     # engine-hfscan.json key of a first-party record (a repo id has no colon)
# a bare host name: lower-case labels joined by single dots, no scheme, port, path, wildcard or trailing dot
HOST_RE = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
# an address a first-party claim may use: https, an ASCII host, port 443 or none, a plain path; no userinfo, query,
# fragment, backslash, space or control character (urlsplit would quietly drop a tab or newline: this never does)
HTTPS_RE = re.compile(r"[Hh][Tt][Tt][Pp][Ss]://(?P<host>[A-Za-z0-9.-]+)(?::(?P<port>443))?(?P<path>/[A-Za-z0-9._~/%+-]*)?")
ORIGIN_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,39}")    # a maker id: the list's maker column, lower-cased, one word
def maker_id(maker):
    return (maker or "").strip().lower()


def vault_first_party_file():
    """-> the configured vault's first-party-hosts.tsv when it exists, else None. The configured vault only
    (gt_farm_levels.configured_vault: ~/.claude/vault-config.json `vault_path`); there is no argument, so a caller's
    --vault or $GT_VAULT can never choose the list."""
    import gt_farm_levels as LV                 # beside this module; standard library only
    vault = LV.configured_vault()
    p = os.path.join(vault, FIRST_PARTY_FILE) if vault else ""
    return p if p and os.path.isfile(p) else None


def first_party_hosts():
    """-> {host: maker}. The configured vault's first-party-hosts.tsv (vault_first_party_file) replaces the shipped
    templates/first-party-hosts.tsv when it exists (the owner's list; a service row cannot add a host). Lines starting
    with # are comments; fields are tab-separated: host, maker, note. A line whose host is not a bare host name (a
    wildcard, a scheme, a port, a path) is ignored."""
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (vault_first_party_file(), os.path.join(os.path.dirname(here), "templates", FIRST_PARTY_FILE)):
        if p and os.path.isfile(p):
            out = {}
            with open(p, encoding="utf-8") as fh:
                for line in fh:
                    if line.strip() and not line.lstrip().startswith("#"):
                        f = line.rstrip("\r\n").split("\t")
                        host = f[0].strip().lower()
                        maker = f[1].strip() if len(f) > 1 else ""
                        if HOST_RE.fullmatch(host):
                            out[host] = maker
            return out
    return {}


def https_host(url):
    """-> the lower-case host of a strict https address (HTTPS_RE: port 443 or none, no userinfo, query, fragment or
    odd character), else None."""
    m = HTTPS_RE.fullmatch(url) if isinstance(url, str) else None
    host = m.group("host").lower() if m else ""
    return host if HOST_RE.fullmatch(host) else None


LOTR_TRANSPORT = "lotr"
CONN_ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]*@[a-z0-9][a-z0-9._-]*")    # LOTR's own id shape (registry.CONN_ID)


def transport_of(engine):
    """-> the row's transport as every reader compares it: stripped and lower-cased. gt_farm_send.engine_from_row stores
    it this way, so the send dispatch (an exact `== "lotr"`) and this module can never disagree about a lotr row."""
    return str((engine or {}).get("transport") or "").strip().lower()


def is_lotr(engine):
    """True when the row sends through a LOTR connection: the one test _claim, lotr_pin and request_host use."""
    return transport_of(engine) == LOTR_TRANSPORT


def lotr_registry_path():
    """LOTR's registry for the gateway the farm sends through: the same home gt_farm_send.lotr_client opens, LOTR's
    default (~/.config/gt-lotr/personal). No environment variable moves it (design 28 P2a)."""
    return os.path.join(os.path.expanduser("~"), ".config", "gt-lotr", "personal", "registry.json")


def lotr_entry(engine):
    """-> {"base_url", "hosts", "reply_stream", "signin"} as LOTR's registry holds them for a `transport: lotr` row's
    connection (reply_stream: the field or ""; signin: its credential is a `signin:` ref; the ref itself is not returned),
    else None. Fails
    closed: no registry, no entry, two entries with the id, a zone that is not the id's, a non-http kind, a base_url that
    is not a string, or a network.hosts that is not a non-empty list of strings all give None. The address itself is
    NOT judged here: gt_farm_egress.real_destination does that, for every wire. Never the network."""
    if not is_lotr(engine):
        return None
    cid = (engine.get("connection") or "").strip()
    if not CONN_ID_RE.fullmatch(cid):
        return None
    try:
        with open(lotr_registry_path(), encoding="utf-8") as fh:
            reg = json.load(fh)
    except (OSError, ValueError):
        return None
    conns = reg.get("connections") if isinstance(reg, dict) else None
    if not isinstance(conns, list):
        return None
    found = [c for c in conns if isinstance(c, dict) and c.get("id") == cid]
    if len(found) != 1:
        return None
    entry = found[0]
    zone = reg.get("zone")
    if (zone is not None and zone != cid.split("@", 1)[1]) or entry.get("kind") != "http":
        return None
    base = entry.get("base_url")
    net = entry.get("network")
    hosts = net.get("hosts") if isinstance(net, dict) else None
    if not isinstance(base, str) or not isinstance(hosts, list) or not hosts or not all(isinstance(h, str) for h in hosts):
        return None
    stream, auth = entry.get("reply_stream"), entry.get("auth")
    ref = auth.get("token_ref") if isinstance(auth, dict) else None
    return {"base_url": base, "hosts": [h.strip().lower() for h in hosts],
            "reply_stream": stream if isinstance(stream, str) else "",
            "signin": isinstance(ref, str) and ref.startswith("signin:")}


def lotr_pin(engine):
    """-> {"host", "hosts", "base_url"} for a `transport: lotr` row whose registry entry (lotr_entry) is https on 443
    without userinfo and whose base_url host is in network.hosts, else None. The registry, not the row, is the
    authority: changing a connection's address takes a terminal and a typed code, a row is session-editable (design 26
    C1). The first-party exemption and request shaping use it; the wire gates use lotr_entry through
    gt_farm_egress.wire_hosts (a local connection is plain http)."""
    entry = lotr_entry(engine)
    if not entry:
        return None
    base = entry["base_url"]
    try:
        u = urllib.parse.urlsplit(base)
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        return None
    if u.scheme != "https" or u.username or u.password or port not in (None, 443) or not host or https_host(base) != host:
        return None
    if host not in entry["hosts"]:
        return None
    return {"host": host, "hosts": entry["hosts"], "base_url": base}


def request_host(engine):
    """-> the host this engine's requests go to, lower-case, or "": for a `transport: lotr` row the host LOTR's registry
    pins (never the row's base_url), else the row's base_url host. For request shaping (gt_farm_send._endpoint_fixes),
    not for the exemption."""
    if is_lotr(engine):
        return (lotr_pin(engine) or {}).get("host") or ""
    import gt_farm_egress as EG                  # the one parser of a row's address (real_destination)
    return EG.url_host(engine.get("base_url"))


def _claim(engine):
    """-> (maker or None, host or "", why-not or ""). The one place the first-party rule is decided."""
    origin = maker_id(engine.get("origin"))
    if not origin:
        return None, "", "the row names no origin"
    if not ORIGIN_RE.fullmatch(origin):
        return None, "", "origin %r is not a maker id (one lower-case word from the first-party list)" % origin
    if engine.get("local"):
        return None, "", "a local engine is never first-party"
    if (engine.get("hf_repo") or "").strip():
        return None, "", "the row names an hf_repo, so its model is open weights and the scan applies"
    listed = first_party_hosts()
    makers = {maker_id(m) for m in listed.values() if m}
    if origin not in makers:
        return None, "", "%s is not a maker on the first-party list" % origin
    if is_lotr(engine):
        pin = lotr_pin(engine)
        if not pin:
            return None, "", ("LOTR's registry has no usable https pin for connection %s"
                              % (engine.get("connection") or "(none)"))
        host = pin["host"]
        others = [h for h in pin["hosts"] if maker_id(listed.get(h)) != origin]
        if maker_id(listed.get(host)) != origin or others:
            return None, host, ("the connection may reach %s, which is not one of %s's listed hosts"
                                % ((others or [host])[0], origin))
        return listed[host], host, ""
    host = https_host(engine.get("base_url"))
    if not host:
        return None, "", "its address is not a plain https address on port 443 (no userinfo, query or fragment)"
    if maker_id(listed.get(host)) != origin:
        return None, host, "%s is not one of %s's listed hosts" % (host, origin)
    return listed[host], host, ""


def first_party(engine):
    """-> the maker's name when this hosted engine is a first-party engine, else None (module docstring: origin names a
    listed maker, no hf_repo, not local, and its host is https on exactly one of THAT maker's listed hosts; a lotr row's
    host is LOTR's pin, every pinned host that maker's, and the row's own base_url is never read: design 26 K2/C1)."""
    return _claim(engine)[0]


def first_party_why(engine):
    """-> None when the row is first-party or claims nothing (no origin); else why its claim does not hold."""
    if not maker_id(engine.get("origin")):
        return None
    maker, _host, why = _claim(engine)
    return None if maker else why


def record_first_party(engine, now=None):
    """Record a first-party pass in engine-hfscan.json ("first-party:<name>": state, maker, host, at), only when it
    changed or is older than the cache's freshness window, so a send does not rewrite the file each time. Information
    only: the exemption is always recomputed (first_party), never read back from here. A write failure is ignored."""
    maker, host, _why = _claim(engine)
    if not maker or not engine.get("name"):
        return
    now = now or datetime.datetime.now()
    d = load()
    key = RECORD_PREFIX + str(engine["name"])
    old = d.get(key) if isinstance(d.get(key), dict) else {}
    if old.get("state") == FIRST_PARTY and old.get("maker") == maker and old.get("host") == host and _fresh(old, now):
        return
    d[key] = {"state": FIRST_PARTY, "maker": maker, "host": host, "at": _stamp(now),
              "note": "%s: the maker's own hosted model on its listed host; no weights, so no file scan" % PROVENANCE_WORDS}
    try:
        _write(d)
    except OSError:
        pass


def verdict(engine, now=None, scan=None):
    """-> {state, ok, maker, override}: the ONE answer to "does this engine pass the Hugging Face gate", for the send path,
    the engines table and the Farming page, so they cannot disagree (ADR-49). ok is true for a first-party engine on its
    maker's own host (provenance only: there is no file to scan), for a LOCAL engine with `hf_override yes`, and for a
    clean scan; a hosted override never counts.
    state is first-party, or the cached scan's state (clean|issues|unscanned|not-found|error|no-repo|no-scan).
    `scan` (the send path only): a check() result for this row's hf_repo, used in place of the cache entry."""
    maker = first_party(engine)
    if maker:
        return {"state": FIRST_PARTY, "ok": True, "maker": maker, "override": False}
    st, over = standing(engine, now)
    repo = (engine.get("hf_repo") or "").strip()
    if isinstance(scan, dict) and repo and scan.get("repo") == repo and scan.get("state") in STATES:
        st = scan["state"]
    over_ok = bool(over) and bool(engine.get("local"))
    return {"state": st, "ok": st == "clean" or over_ok, "maker": None, "override": bool(over)}


def standing(engine, now=None):
    """-> (state, overridden) from the cache only, never the network: state is clean|issues|unscanned|not-found|
    error|no-repo|no-scan."""
    repo = (engine.get("hf_repo") or "").strip()
    over = engine.get("hf_override") == "yes"
    if not repo:
        return "no-repo", over
    e = cached(repo, now)
    return (e["state"] if e else "no-scan"), over


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("engines", nargs="*")
    ap.add_argument("--vault")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--services")
    ap.add_argument("--refresh", action="store_true")
    a = ap.parse_args(argv)
    import gt_farm_send as F
    try:
        vault = F.vault_path(a.vault)
        sp = F.services_path(a.services, vault)
        if not sp:
            return _fail("no service table: pass --vault or --services")
        rows = [F.engine_from_row(r) for r in F.parse_services(sp)]
    except SystemExit as ex:
        return _fail(ex)
    if not a.all and not a.engines:
        return _fail("name an engine or pass --all")
    names = [r["name"] for r in rows] if a.all else a.engines
    by = {r["name"]: r for r in rows}
    bad = 0
    for n in names:
        r = by.get(n)
        if r is None:
            print("%-24s not in the service table" % n); bad += 1; continue
        maker = first_party(r)
        if maker:
            record_first_party(r)
            print("%-24s %s: %s's own model on %s (provenance checked against the first-party list; there are no "
                  "weights to scan)" % (n, PROVENANCE_WORDS, maker, _claim(r)[1]))
            continue
        why = first_party_why(r)
        if why:
            print("%-24s not first-party: %s (origin %s); the Hugging Face rule applies" % (n, why, r.get("origin")))
        if not r.get("hf_repo"):
            print("%-24s no hf_repo set%s" % (n, "  (override: yes)" if r.get("hf_override") == "yes" else "")); bad += 1; continue
        res = check(r["hf_repo"], refresh=a.refresh)
        extra = ("  issues: " + ", ".join(res["files_with_issues"][:5])) if res["files_with_issues"] else ""
        print("%-24s %-9s %s  (scan %s; original repo, not the served build)%s%s" % (
            n, res["state"], r["hf_repo"], res["at"], extra, "  override: yes" if r.get("hf_override") == "yes" else ""))
        bad += res["state"] != "clean"
    return 3 if bad else 0


def _fail(msg):
    print(msg)
    return 2


if __name__ == "__main__":
    sys.exit(main())
