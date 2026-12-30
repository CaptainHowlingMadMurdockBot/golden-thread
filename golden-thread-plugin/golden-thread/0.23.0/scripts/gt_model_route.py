#!/usr/bin/env python3
"""gt_model_route.py: find out how this machine reaches its models (gt 0.23.0). Standard library only. Read only.

    gt_model_route.py detect [--json]     what this machine already uses: a model base URL, a network proxy, the
                                          provider that URL points at, how `claude` is started and from which app
    gt_model_route.py check URL [--json]  is URL a usable model proxy address, and which provider does it look like
    gt_model_route.py probe URL [--json]  one request to URL with no credentials: does anything answer there?
    gt_model_route.py find-sheet          the instructions to give Claude when a person does not know their answers

A site may add its own wording in ~/.claude/golden-thread/model-route-hints.json (never shipped here):
  {"hints": [{"host_contains": "text in the host name", "port": 6655, "say": "one plain sentence shown when found"}]}
  ("port" is optional; without it any port matches)

Never prints a secret. A value is shown only when it is an address, with any user name or password in it removed;
a variable whose name says key, token, secret or password is reported by NAME only. Shell start-up files are read for
variable NAMES and line numbers, never for line text. Nothing is written, nothing is contacted.
Exit: 0 | 2 usage.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import urllib.error
import urllib.request

HOME = os.path.expanduser("~")
URL_NAMES = ("ANTHROPIC_BASE_URL",)
PROXY_NAMES = ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "all_proxy", "no_proxy")
SECRET_NAME = re.compile(r"(key|token|secret|pass|auth|credential|bearer)", re.I)
RC_FILES = (".zshrc", ".zprofile", ".zshenv", ".bashrc", ".bash_profile", ".profile", ".config/fish/config.fish")
RC_NAME = re.compile(r"\b(ANTHROPIC_[A-Z0-9_]{1,60}|HTTPS?_PROXY|ALL_PROXY|https?_proxy|all_proxy)\b")
RC_CLAUDE = re.compile(r"(^|\s)(alias\s+claude\s*=|function\s+claude\b|claude\s*\(\)\s*\{)")
URL_RE = re.compile(r"\A(https?)://(?:[^/@\s]*@)?([A-Za-z0-9.\-]{1,253}|\[[0-9A-Fa-f:]{2,45}\])(?::(\d{1,5}))?(/[^\s]{0,200})?\Z")

PROVIDERS = (
    ("anthropic", re.compile(r"(^|\.)anthropic\.com\Z")),
    ("openai", re.compile(r"(^|\.)openai\.com\Z|(^|\.)openai\.azure\.com\Z")),
    ("gemini", re.compile(r"(^|\.)googleapis\.com\Z")),
)
LOOPBACK = re.compile(r"\A(127\.\d{1,3}\.\d{1,3}\.\d{1,3}|localhost|\[::1\])\Z")


def safe_url(text):
    """-> the address with any user name or password removed, or None when it is not a plain http(s) address."""
    if not isinstance(text, str):
        return None
    text = text.strip()
    m = URL_RE.match(text)
    if not m:
        return None
    scheme, host, port, path = m.group(1), m.group(2), m.group(3), m.group(4) or ""
    return "%s://%s%s%s" % (scheme, host, ":" + port if port else "", path)


def classify(url):
    """-> (provider, where): provider is anthropic|openai|gemini|other|unknown; where is local|remote."""
    s = safe_url(url)
    if not s:
        return "unknown", "unknown"
    host = URL_RE.match(s).group(2).lower()
    where = "local" if LOOPBACK.match(host) else "remote"
    for name, rx in PROVIDERS:
        if rx.search(host):
            return name, where
    return "other", where


def describe_env(env):
    out = {"model_base_url": None, "network_proxy": {}, "secret_names_set": []}
    for k in URL_NAMES:
        if env.get(k):
            out["model_base_url"] = safe_url(env[k]) or "(set, not a plain address)"
    for k in PROXY_NAMES:
        v = env.get(k)
        if v:
            out["network_proxy"][k] = v if k.lower() == "no_proxy" and len(v) < 200 and "@" not in v else (safe_url(v) or "(set)")
    for k in sorted(env):
        if k.startswith("ANTHROPIC_") and SECRET_NAME.search(k) and env[k]:
            out["secret_names_set"].append(k)
    return out


def settings_env(home):
    """names (and plain addresses) in ~/.claude/settings.json's env block"""
    p = os.path.join(home, ".claude", "settings.json")
    try:
        with open(p, encoding="utf-8") as f:
            env = (json.load(f) or {}).get("env") or {}
    except (OSError, ValueError, AttributeError):
        return {"file": None}
    if not isinstance(env, dict):
        return {"file": p, "names": []}
    names = sorted(k for k in env if isinstance(k, str) and re.match(r"(ANTHROPIC_|HTTPS?_PROXY|ALL_PROXY|CLAUDE_CODE_)", k, re.I))
    urls = {k: safe_url(env[k]) for k in names if k in URL_NAMES and isinstance(env.get(k), str) and safe_url(env[k])}
    return {"file": p, "names": names, "addresses": urls}


def rc_scan(home):
    """-> [{file, line, name|claude_launcher}]: where a start-up file sets a model/proxy variable or defines claude"""
    found = []
    for rel in RC_FILES:
        p = os.path.join(home, rel)
        try:
            if os.path.getsize(p) > 1_000_000:
                continue
            with open(p, encoding="utf-8", errors="replace") as f:
                for n, line in enumerate(f, 1):
                    if line.lstrip().startswith("#"):
                        continue
                    line = line[:2000]
                    m = RC_NAME.search(line)
                    if m:
                        found.append({"file": "~/" + rel, "line": n, "name": m.group(1)})
                    if RC_CLAUDE.search(line):
                        found.append({"file": "~/" + rel, "line": n, "claude_launcher": True})
        except OSError:
            continue
    return found[:40]


def launch_app(env):
    app = env.get("TERM_PROGRAM") or ""
    bundle = env.get("__CFBundleIdentifier") or ""
    return {"terminal_program": app[:60] if re.match(r"[\w. -]*\Z", app) else "(odd name)",
            "bundle": bundle[:80] if re.match(r"[\w.\-]*\Z", bundle) else "(odd name)",
            "in_vscode": bool(env.get("VSCODE_PID") or env.get("VSCODE_INJECTION")),
            "gt_window": bool(env.get("GT_UI") or env.get("GT_WINDOW"))}


def mac_proxy():
    if sys.platform != "darwin" or not shutil.which("scutil"):
        return None
    try:
        r = subprocess.run(["scutil", "--proxy"], capture_output=True, timeout=5, text=True)
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = {}
    for line in r.stdout.splitlines():
        m = re.match(r"\s*(HTTPSEnable|HTTPEnable|HTTPSProxy|HTTPProxy|HTTPSPort|HTTPPort|ProxyAutoConfigEnable|ProxyAutoConfigURLString)\s*:\s*(\S+)", line)
        if m:
            k, v = m.group(1), m.group(2)
            out[k] = (safe_url(v) or "(set)") if k.endswith("URLString") else v
    return out or None


def site_hints(url, home=None):
    """-> the plain sentences a site-supplied hints file wants shown for this address's host (max 3, 300 chars each)."""
    home = home or HOME
    s = safe_url(url or "")
    if not s:
        return []
    m = URL_RE.match(s)
    host, port = m.group(2).lower(), m.group(3)
    try:
        with open(os.path.join(home, ".claude", "golden-thread", "model-route-hints.json"), encoding="utf-8") as fh:
            items = (json.load(fh) or {}).get("hints") or []
    except (OSError, ValueError, AttributeError):
        return []
    out = []
    for h in items if isinstance(items, list) else []:
        if isinstance(h, dict) and isinstance(h.get("host_contains"), str) and isinstance(h.get("say"), str) \
                and h["host_contains"] and h["host_contains"].lower() in host \
                and (h.get("port") is None or str(h.get("port")) == (port or "")):
            out.append(re.sub(r"[\x00-\x1f]", " ", h["say"])[:300])
    return out[:3]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def probe(url, timeout=6):
    """One GET to URL/v1/models with no credentials and no redirects. Any HTTP answer shows something listens
    there; a 401 or 403 is the normal answer to a request with no login. -> a dict, never a secret."""
    s = safe_url(url)
    if not s:
        return {"ok": False, "answered": False, "meaning": "not a plain http or https address"}
    target = s.rstrip("/") + "/v1/models"
    req = urllib.request.Request(target, headers={"User-Agent": "gt-model-route", "Accept": "application/json"})
    opener = urllib.request.build_opener(_NoRedirect)
    status, body, err = None, b"", None
    try:
        with opener.open(req, timeout=timeout) as r:
            status, body = r.status, r.read(4096)
    except urllib.error.HTTPError as e:
        status = e.code
        try:
            body = e.read(4096)
        except OSError:
            body = b""
    except (urllib.error.URLError, socket.timeout, OSError) as e:
        err = type(getattr(e, "reason", e)).__name__
    if status is None:
        return {"ok": True, "answered": False, "address": s,
                "meaning": "nothing answered (%s): the address is not set up, or not reachable from here" % err}
    said = ""
    try:
        j = json.loads(body.decode("utf-8", "replace"))
        m = (j.get("error") or {}).get("message") if isinstance(j, dict) and isinstance(j.get("error"), dict) else j.get("message") if isinstance(j, dict) else ""
        said = re.sub(r"[\x00-\x1f]", " ", m)[:120] if isinstance(m, str) else ""
    except ValueError:
        pass
    meaning = {200: "it answers and lists models without a login",
               401: "it answers and wants a login: something is listening and it looks like a model service",
               403: "it answers and refuses access: something is listening, you may not be allowed in",
               404: "something answers but not at the usual model path: it may be a different kind of service",
               }.get(status, "something answered with HTTP %d" % status)
    return {"ok": True, "answered": True, "address": s, "status": status, "meaning": meaning, "reply": said}


def detect(env=None, home=None):
    env = os.environ if env is None else env
    home = home or HOME
    d = describe_env(env)
    se = settings_env(home)
    url = d["model_base_url"] or (se.get("addresses") or {}).get("ANTHROPIC_BASE_URL")
    provider, where = classify(url) if url else ("anthropic", "direct")
    return {
        "model_base_url": url,
        "provider_guess": provider,
        "where": where,
        "network_proxy": d["network_proxy"],
        "secret_names_set": d["secret_names_set"],
        "settings_json": se,
        "start_up_files": rc_scan(home),
        "claude_on_path": shutil.which("claude"),
        "started_from": launch_app(env),
        "macos_proxy": mac_proxy(),
        "site_hints": site_hints(url, home),
    }


def proxy_url(home=None):
    """-> the loopback proxy address Claude Code's settings.json names (ANTHROPIC_BASE_URL), or "". The installer
    uses it so nobody types it. Never raises."""
    try:
        import gt_provider
        url = (settings_env(home or HOME).get("addresses") or {}).get("ANTHROPIC_BASE_URL") or ""
        loopback = url.startswith(("http://localhost", "http://127.0.0.1", "http://[::1]",
                                   "https://localhost", "https://127.0.0.1", "https://[::1]"))
        return url if url and loopback and gt_provider.url_ok(url) else ""
    except Exception:                                   # noqa: BLE001 -- nothing found
        return ""


def plain(d):
    lines = []
    if d["model_base_url"]:
        lines.append("Model address: %s (%s, %s)" % (d["model_base_url"], d["provider_guess"], d["where"]))
    else:
        lines.append("Model address: none set, so Claude goes straight to Anthropic.")
    if d["network_proxy"]:
        lines.append("Network proxy: " + ", ".join("%s=%s" % kv for kv in sorted(d["network_proxy"].items())))
    if d["macos_proxy"]:
        lines.append("macOS proxy settings are on: " + ", ".join("%s=%s" % kv for kv in sorted(d["macos_proxy"].items())))
    for r in d["start_up_files"]:
        lines.append("%s line %d: %s" % (r["file"], r["line"], "defines how claude starts" if r.get("claude_launcher") else "sets " + r["name"]))
    lines.append("claude is at: %s" % (d["claude_on_path"] or "not on the path"))
    sf = d["started_from"]
    lines.append("This was started from: %s%s" % (sf["terminal_program"] or sf["bundle"] or "unknown",
                                                  " (VS Code)" if sf["in_vscode"] else ""))
    for h in d.get("site_hints") or []:
        lines.append(h)
    if d["secret_names_set"]:
        lines.append("Credential variables set (names only): " + ", ".join(d["secret_names_set"]))
    return "\n".join(lines)


FIND_SHEET = """HELP A PERSON FIND HOW THEY REACH THEIR MODELS (read only; never print a key, token or password)

Run: python3 gt_model_route.py detect --json   and read what it found.
Then, only if the answer is still unclear, look in these places for NAMES and ADDRESSES, never secret values:
  1. The shell start-up files it listed (line numbers are given): which variable is set, and to what address.
  2. ~/.claude/settings.json, the "env" block: names and the address only.
  3. The app that starts Claude (Terminal, iTerm, VS Code, a company launcher): its settings for an environment.
  4. A company page or ticket that says "Claude" or "AI gateway": the address it gives.
Ask the person: "Does your company give you a special web address for Claude or for AI models?" If yes, that is the
model address. If they use OpenAI or Gemini models, the translation proxy is needed too.
Then run: python3 gt_model_route.py probe ADDRESS   (one request, no login; any answer, even \"no access\", shows it is set up;
no answer means it is not set up yet).
Report back: the address (no user name or password), the provider, whether it is on this machine or elsewhere, and
which app starts Claude. Do not change any file. The person types the final answer into setup."""


def main(argv):
    as_json = "--json" in argv
    argv = [a for a in argv if a != "--json"]
    if not argv:
        sys.stderr.write(__doc__)
        return 2
    if argv[0] == "detect" and len(argv) == 1:
        d = detect()
        print(json.dumps(d, indent=2) if as_json else plain(d))
        return 0
    if argv[0] == "proxy-url" and len(argv) == 1:
        print(proxy_url())
        return 0
    if argv[0] == "check" and len(argv) == 2:
        s = safe_url(argv[1])
        if not s:
            r = {"ok": False, "problem": "not a plain http or https address"}
        elif "@" in argv[1].split("//", 1)[-1].split("/", 1)[0]:
            r = {"ok": False, "problem": "the address has a user name or password in it; leave that out, keys are stored separately"}
        else:
            p, w = classify(s)
            r = {"ok": True, "url": s, "provider_guess": p, "where": w,
                 "needs_translator": p in ("openai", "gemini")}
        print(json.dumps(r) if as_json else ("%s" % (r.get("url") or r["problem"])))
        return 0 if r["ok"] else 1
    if argv[0] == "probe" and len(argv) == 2:
        r = probe(argv[1])
        r["site_hints"] = site_hints(argv[1])
        print(json.dumps(r) if as_json else "\n".join([r["meaning"]] + ([("It said: " + r["reply"])] if r.get("reply") else []) + r["site_hints"]))
        return 0 if r.get("answered") else 1
    if argv[0] == "find-sheet" and len(argv) == 1:
        print(FIND_SHEET)
        return 0
    sys.stderr.write(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
