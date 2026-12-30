#!/usr/bin/env python3
"""gt_phone_repos -- make the two GitHub repositories the phone relay needs (0.23.0), idempotently.

  relay repository  PRIVATE, default <login>/gt-phone-relay. The Mac and the phone exchange sealed files through
                    it (gt_phone_relay.py). This tool writes only a README.md on its default branch, saying what
                    the repository is for and that it holds encrypted data; the relay makes its own orphan branch
                    (`gt_phone_relay.py setup --home-mac ... --create-branch`), so nothing else is made here.
  pages repository  PUBLIC, default <login>/gt-phone-app: index.html (the module's templates/phone.html, its hash
                    checked against the module's MANIFEST.json) and a short README.md, served by GitHub Pages from
                    the default branch (main), path /, with https enforced. The page is published byte for byte,
                    with one exception: when this Mac's relay config has a `home_server`, that server's https origin
                    is added to the page's connect-src. So the PUBLIC page then names the home server. With none, the
                    page connects to GitHub only. Run apply again after setting up, moving or removing a home server.

It uses the `gh` login already on this Mac (argv only, never a shell). It never reads, stores, prints or makes a
token: GitHub has no API for fine-grained tokens, so it prints the manual steps for one limited to the relay
repository (Contents: read and write), which the phone keeps in its own browser.

Refusals (nothing is changed, exit 2): the relay repository is the bridge's own mailbox repository (its `remote`
file in $BRIDGE_HOME or ~/.agent-bridge); an existing relay repository is not private; an existing pages
repository is not public; the two names are the same; the page's hash does not match the MANIFEST; the
pre-publish check finds a token-shaped string, a long key-shaped string, a name on the do-not-publish list, an
absolute home path or an email address in a file bound for the public repository.
Every check runs before the first change. It never force-pushes, never deletes a repository or a file, and touches
no repository but these two. An existing file it wrote is updated by an ordinary commit only when it differs
(the relay repository's README is left as it is).

What exists is recorded in ~/.claude/golden-thread/phone-relay/repos.json (mode 600; names and URLs only).

Use a dedicated GitHub account or organization for the phone page and publish nothing else there (--owner): every
GitHub Pages site of one account shares the origin https://<account>.github.io, so a script on any other Pages site
of that account could use the phone's keys (not extractable, but usable) and its stored token. Every run prints this
(ORIGIN_WARNING); gt does not solve it in code.

Command line:
    gt_phone_repos.py [plan] [--owner O] [--relay-name N] [--pages-name N] [--json]   dry run: changes nothing
    gt_phone_repos.py apply [--owner O] [--relay-name N] [--pages-name N] [--json]    makes what is missing
    gt_phone_repos.py status [--json]                                                 what exists, read only
--module-dir points at another copy of the bridge module (the installer's staging copy; tests).
Exit codes: 0 ok, 2 refused, 3 gh missing or not logged in / module files missing, 4 a gh call failed.
"""
import argparse, base64, hashlib, json, os, re, subprocess, sys, time, urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import gt_phone_relay as R  # noqa: E402  -- bridge_repo(), the private-file writer, the relay's names

RELAY_DEFAULT = "gt-phone-relay"
PAGES_DEFAULT = "gt-phone-app"
OWNER_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})\Z")
NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,100}\Z")
API_HEADERS = ["-H", "Accept: application/vnd.github+json", "-H", "X-GitHub-Api-Version: 2022-11-28"]
TOKEN_URL = "https://github.com/settings/personal-access-tokens/new"
# MEDIUM-2 (S1 review), not solved in code: every GitHub Pages site of one account shares the origin
# https://<account>.github.io, so a script on any other Pages site of that account could use the phone's keys (not
# extractable, but usable) and its stored token.
ORIGIN_WARNING = ("use a dedicated GitHub account or organization for the phone page and publish nothing else there: "
                  "every GitHub Pages site of one account shares the origin https://<account>.github.io, so a script "
                  "on any other Pages site of that account could use the phone's keys and its stored token")

RELAY_README = (
    "# gt phone relay\n\n"
    "This private repository carries the Golden Thread (gt) phone relay's messages between one paired phone and "
    "the home Mac. Its files live on the relay's own branch (`gt-phone` unless set otherwise) and are encrypted "
    "and signed: they cannot be read or forged without the pairing key, which stays on the Mac and the paired "
    "phone.\n\n"
    "Keep this repository PRIVATE and use it for nothing else. The agent bridge's mailbox is a different "
    "repository.\n").encode("utf-8")

PAGES_README = (
    "# gt phone page\n\n"
    "The static phone page of the Golden Thread (gt) phone relay, served by GitHub Pages. `index.html` is the "
    "bridge module's `templates/phone.html`; its security policy names the owner's home server when one is set up.\n\n"
    "It holds no repository name, token or key: the pairing link brings them in its fragment, which never reaches "
    "a server. Nothing else belongs in this repository.\n").encode("utf-8")

# The pre-publish check. A hit names the rule and the line, never the text it matched.
TOKEN_SHAPES = re.compile(r"(?:gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,}|"
                          r"-----BEGIN [A-Z ]*PRIVATE KEY-----|AKIA[0-9A-Z]{16})")
LONG_KEY = re.compile(r"[A-Za-z0-9+/_-]{40,}={0,2}")
CSP_HASH = re.compile(r"sha(?:256|384|512)-")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
HOME_PATH = re.compile(r"(?:/Users/|/home/)[A-Za-z0-9._-]+|[A-Za-z]:\\+Users\\+[A-Za-z0-9._ -]+", re.I)
WORD3 = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{3}(?![A-Za-z0-9])")
# Names that must never be published, kept as hashes of the upper-cased word so this public file names none.
NAME_HASHES = {"87b68bc54675f0f5bc7911cf3d3777cd293ec25e6f66e2db2e300b9fdac45b9f",
               "5a06b98b21528d307de51a5b5ab38d9650147fa5c022187dac64956cb5e74d9e"}


class Refused(Exception):
    def __init__(self, msg, rc=2):
        super().__init__(msg)
        self.rc = rc


class GhFailed(Exception):
    pass


# ---------------------------------------------------------------- gh

def find_gh():
    """`gh` as an absolute path: the console server runs under a bare PATH (owner, 2026-11-19: the relay logged "gh could
    not run (FileNotFoundError)" and the phone sat on "Waiting for the Mac"). PATH first, then the usual install folders."""
    import shutil
    found = shutil.which("gh")
    if found:
        return found
    for d in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", os.path.expanduser("~/.local/bin")):
        p = os.path.join(d, "gh")
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return "gh"


class Gh:
    """`gh api` through argv. dry=True: any call that is not a GET is refused before it runs (the plan's guard)."""

    def __init__(self, dry, gh=None):
        self.dry, self.gh = dry, gh or find_gh()

    def api(self, method, path, body=None, ok404=False):
        if self.dry and method != "GET":
            raise AssertionError("a dry run tried %s %s" % (method, path))
        argv = [self.gh, "api", "-X", method] + API_HEADERS + [path] + (["--input", "-"] if body is not None else [])
        env = {k: v for k, v in os.environ.items()
               if k not in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GH_HOST")}
        try:
            p = subprocess.run(argv, input=json.dumps(body) if body is not None else None, capture_output=True,
                               text=True, timeout=60, env=env, stdin=None if body is not None else subprocess.DEVNULL)
        except FileNotFoundError:
            raise Refused("the GitHub CLI (gh) is not installed or not on PATH", 3)
        except (OSError, subprocess.SubprocessError) as exc:
            raise GhFailed("gh could not run (%s)" % type(exc).__name__)
        if p.returncode != 0:
            said = (p.stdout or "") + (p.stderr or "")
            if ok404 and re.search(r"HTTP 404|Not Found", said):
                return None
            first = next((ln for ln in (p.stderr or "").splitlines() if ln.strip()), "")
            first = TOKEN_SHAPES.sub("[token]", first)[:200]
            raise GhFailed("gh api %s %s failed (exit %d)%s" % (method, path, p.returncode,
                                                                 (": " + first) if first else ""))
        try:
            return json.loads(p.stdout) if (p.stdout or "").strip() else {}
        except ValueError:
            raise GhFailed("gh api %s %s answered something that is not JSON" % (method, path))


# ---------------------------------------------------------------- local checks

def module_files(module_dir):
    """-> the page's bytes, verified against the module's MANIFEST.json. Refused (3) when it cannot be checked."""
    man_path = os.path.join(module_dir, "MANIFEST.json")
    page_path = os.path.join(module_dir, "templates", "phone.html")
    try:
        with open(man_path, encoding="utf-8") as fh:
            entry = json.load(fh)["files"]["templates/phone.html"]
        with open(page_path, "rb") as fh:
            page = fh.read()
    except (OSError, ValueError, KeyError, TypeError):
        raise Refused("the bridge module's MANIFEST.json or templates/phone.html cannot be read under %s"
                      % module_dir, 3)
    if hashlib.sha256(page).hexdigest() != entry.get("sha256") or len(page) != entry.get("bytes"):
        raise Refused("templates/phone.html does not match the hash its MANIFEST.json records: not published")
    return page


def home_origin(home):
    """-> "https://HOST" of the home server set up on this Mac (the relay config's `home_server`), or None when there is
    none. Refused when one is set up but cannot be used, or the config cannot be read: nothing is published on a guess."""
    try:
        cfg = R.load_config(home)
    except R.Refused as exc:
        raise Refused(str(exc))
    if "home_server" not in cfg:
        return None
    hs = cfg["home_server"] if isinstance(cfg["home_server"], dict) else {}
    why = R._servers_lib().gitea_problem(hs.get("api"), hs.get("repo"), hs.get("branch"))
    if why:
        raise Refused("the home server set up on this Mac cannot be used, so nothing was published: %s" % why)
    return "https://" + urllib.parse.urlsplit(hs["api"]).netloc.lower()


def published_page(page, origin):
    """The template as it is published: `origin` (the home server's, or None) joins the policy's connect-src. The one
    change made to the verified template; the script and style hashes do not cover the policy."""
    if origin is None:
        return page
    old = b"connect-src https://api.github.com;"
    if page.count(old) != 1:
        raise Refused("templates/phone.html's security policy is not the one expected: not published")
    return page.replace(old, old[:-1] + b" " + origin.encode("ascii") + b";")


PAGE_EXTRAS = ("sw.js", "manifest.webmanifest", "icon-192.png", "icon-512.png")   # beside the page: installable, push


def extra_files(module_dir):
    """-> [(name, bytes)] for PAGE_EXTRAS, each verified against the module's MANIFEST.json like the page."""
    out = []
    for name in PAGE_EXTRAS:
        try:
            with open(os.path.join(module_dir, "MANIFEST.json"), encoding="utf-8") as fh:
                entry = json.load(fh)["files"]["templates/" + name]
            with open(os.path.join(module_dir, "templates", name), "rb") as fh:
                data = fh.read()
        except (OSError, ValueError, KeyError, TypeError):
            raise Refused("templates/%s cannot be read or is not in the module's MANIFEST.json" % name, 3)
        if hashlib.sha256(data).hexdigest() != entry.get("sha256") or len(data) != entry.get("bytes"):
            raise Refused("templates/%s does not match the hash its MANIFEST.json records: not published" % name)
        out.append((name, data))
    return out


def prepublish_hits(data, emails=()):
    """-> [(line, rule)] for a file bound for a PUBLIC repository; [] = clean."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return [(0, "not UTF-8 text")]
    home = os.path.expanduser("~")
    hits = []
    for n, line in enumerate(text.splitlines(), 1):
        if TOKEN_SHAPES.search(line):
            hits.append((n, "a token-shaped string"))
        for m in LONG_KEY.finditer(line):
            if not CSP_HASH.match(m.group(0)):
                hits.append((n, "a long key-shaped string"))
                break
        if any(hashlib.sha256(w.upper().encode()).hexdigest() in NAME_HASHES for w in WORD3.findall(line)):
            hits.append((n, "a name on the do-not-publish list"))
        if HOME_PATH.search(line) or (len(home) > 1 and home in line):
            hits.append((n, "an absolute home path"))
        if EMAIL.search(line) or any(e and e.lower() in line.lower() for e in emails):
            hits.append((n, "an email address"))
    return hits


def owner_emails(user):
    out = [str(user.get("email") or "")]
    try:
        p = subprocess.run(["git", "config", "--get", "user.email"], capture_output=True, text=True, timeout=10,
                           stdin=subprocess.DEVNULL)
        out.append(p.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return [e for e in out if "@" in e]


def check_public(name, data, emails):
    hits = prepublish_hits(data, emails)
    if hits:
        raise Refused("pre-publish check refused %s (nothing was published): %s" % (
            name, "; ".join("line %d: %s" % h for h in hits[:10])))


def gt_settings_path(module_dir):
    """The core gt's gt_settings.py beside this module (plugin cache: gt/<ver>; source tree: golden-thread/<ver>)."""
    base = os.path.dirname(os.path.dirname(os.path.abspath(module_dir)))
    best = None
    for fam in ("gt", "golden-thread"):
        d = os.path.join(base, fam)
        try:
            vers = [v for v in os.listdir(d) if re.fullmatch(r"\d+\.\d+\.\d+", v)]
        except OSError:
            continue
        for v in sorted(vers, key=lambda s: tuple(int(x) for x in s.split(".")), reverse=True):
            p = os.path.join(d, v, "scripts", "gt_settings.py")
            if os.path.isfile(p):
                best = best or p
    return best or "gt_settings.py"


def record_path(home):
    return os.path.join(R.relay_dir(home), "repos.json")


# ---------------------------------------------------------------- the work

class Run:
    def __init__(self, gh, home, owner, relay_name, pages_name, module_dir):
        self.gh, self.home, self.module_dir = gh, home, module_dir
        self.owner, self.relay_name, self.pages_name = owner, relay_name, pages_name
        self.steps = []
        self.notes = []
        self.relay = {}
        self.pages = {}

    def step(self, what, state):
        self.steps.append({"what": what, "state": state})

    # -- repositories

    def repo(self, name):
        return self.gh.api("GET", "repos/%s/%s" % (self.owner, name), ok404=True)

    def ensure_repo(self, name, private, description):
        want = "private" if private else "public"
        r = self.repo(name)
        full = "%s/%s" % (self.owner, name)
        if r is None:
            self.step("%s repository %s" % (want, full), "create")
            if self.gh.dry:
                return None
            body = {"name": name, "private": private, "description": description, "has_issues": False,
                    "has_wiki": False, "has_projects": False, "auto_init": False}
            path = "user/repos" if self.owner.lower() == self.login.lower() else "orgs/%s/repos" % self.owner
            self.gh.api("POST", path, body)
            r = self.repo(name)
            if r is None:
                raise GhFailed("%s was created but cannot be read back" % full)
        else:
            self.step("%s repository %s" % (want, full), "exists")
        vis = str(r.get("visibility") or ("private" if r.get("private") else "public")).lower()
        if vis != want:
            raise Refused("%s exists and is %s; the %s repository must be %s. Nothing was changed: make it %s in "
                          "its Settings, or pick another name (--%s-name)" % (
                              full, vis, "relay" if private else "pages", want, want,
                              "relay" if private else "pages"))
        if r.get("archived"):
            raise Refused("%s is archived: nothing was changed" % full)
        perms = r.get("permissions")
        if isinstance(perms, dict) and perms.get("push") is False:
            raise Refused("the gh login cannot push to %s: nothing was changed" % full)
        return r

    def branch_exists(self, name, branch):
        return self.gh.api("GET", "repos/%s/%s/branches/%s" % (self.owner, name, branch), ok404=True) is not None

    def ensure_file(self, name, repo, path, data, update, emails=None):
        """repo: the repository JSON (None when it is still to be made). Returns the branch the file is on."""
        full = "%s/%s" % (self.owner, name)
        if emails is not None:
            check_public("%s %s" % (full, path), data, emails)
        branch = str((repo or {}).get("default_branch") or "main")
        empty = repo is None or not self.branch_exists(name, branch)
        cur = None if empty else self.gh.api("GET", "repos/%s/%s/contents/%s?ref=%s" % (self.owner, name, path,
                                                                                         branch), ok404=True)
        if isinstance(cur, dict) and cur.get("type") == "file":
            try:
                have = base64.b64decode("".join(str(cur.get("content", "")).split()))
            except ValueError:
                have = None
            if have == data:
                self.step("%s %s" % (full, path), "ok")
                return branch
            if not update:
                self.step("%s %s" % (full, path), "differs, left as it is")
                return branch
            self.step("%s %s" % (full, path), "update")
            body = {"message": "gt phone: update %s" % path, "content": base64.b64encode(data).decode("ascii"),
                    "branch": branch, "sha": str(cur.get("sha"))}
        else:
            self.step("%s %s" % (full, path), "create")
            body = {"message": "gt phone: add %s" % path, "content": base64.b64encode(data).decode("ascii")}
            if not empty:
                body["branch"] = branch       # an empty repository: the first commit makes its default branch
        if not self.gh.dry:
            self.gh.api("PUT", "repos/%s/%s/contents/%s" % (self.owner, name, path), body)
        return branch

    def ensure_pages(self, name, repo, branch):
        full = "%s/%s" % (self.owner, name)
        url = ("https://%s/" % name.lower() if name.lower() == "%s.github.io" % self.owner.lower()
               else "https://%s.github.io/%s/" % (self.owner.lower(), name))
        want_src = {"branch": branch, "path": "/"}
        cur = None if repo is None else self.gh.api("GET", "repos/%s/%s/pages" % (self.owner, name), ok404=True)
        if cur is None:
            self.step("GitHub Pages for %s from %s /" % (full, branch), "enable")
            if not self.gh.dry:
                cur = self.gh.api("POST", "repos/%s/%s/pages" % (self.owner, name),
                                  {"build_type": "legacy", "source": want_src}) or {}
        else:
            src = cur.get("source") or {}
            if src.get("branch") != branch or src.get("path") != "/":
                self.step("GitHub Pages source of %s -> %s /" % (full, branch), "update")
                if not self.gh.dry:
                    self.gh.api("PUT", "repos/%s/%s/pages" % (self.owner, name), {"source": want_src})
            else:
                self.step("GitHub Pages for %s from %s /" % (full, branch), "ok")
        if isinstance(cur, dict) and cur.get("html_url"):
            url = str(cur["html_url"])
            url = url if url.endswith("/") else url + "/"
        if isinstance(cur, dict) and cur.get("https_enforced") is True:
            self.step("https enforced on %s" % url, "ok")
        else:
            self.step("https enforced on %s" % url, "enforce")
            if not self.gh.dry:
                try:
                    self.gh.api("PUT", "repos/%s/%s/pages" % (self.owner, name), {"https_enforced": True})
                except GhFailed:
                    self.steps[-1]["state"] = "pending"
                    self.notes.append("GitHub could not enforce https yet (its certificate may still be on the "
                                      "way): run apply again in a few minutes")
        return url

    def go(self, page):
        try:
            user = self.gh.api("GET", "user", ok404=True)
        except GhFailed:
            user = None
        if not isinstance(user, dict) or not user.get("login"):
            raise Refused("gh is not logged in (run `gh auth login` in a terminal)", 3)
        self.login = str(user["login"])
        self.owner = self.owner or self.login
        if not OWNER_RE.match(self.owner):
            raise Refused("--owner must be a GitHub user or organisation name")
        for n in (self.relay_name, self.pages_name):
            if not NAME_RE.match(n) or n in (".", ".."):
                raise Refused("%r is not a repository name" % n)
        if self.relay_name.lower() == self.pages_name.lower():
            raise Refused("the relay and pages repositories must be two different repositories")
        relay_full, pages_full = "%s/%s" % (self.owner, self.relay_name), "%s/%s" % (self.owner, self.pages_name)
        bridge = R.bridge_repo(self.home)
        if bridge and bridge == relay_full.lower():
            raise Refused("%s is the bridge's mailbox repository: the phone relay needs a separate private "
                          "repository of its own (--relay-name)" % relay_full)
        if bridge and bridge == pages_full.lower():
            raise Refused("%s is the bridge's mailbox repository: it can never be the public pages repository"
                          % pages_full)
        emails = owner_emails(user)
        check_public("index.html (templates/phone.html)", page, emails)
        extras = extra_files(self.module_dir)
        for name, data in extras:
            if not name.endswith(".png"):
                check_public("%s (templates/%s)" % (name, name), data, emails)
        check_public("the pages README.md", PAGES_README, emails)

        r = self.ensure_repo(self.relay_name, True, "gt phone relay: encrypted messages between a phone and the "
                                                    "home Mac (private)")
        self.ensure_file(self.relay_name, r, "README.md", RELAY_README, update=False)
        self.relay = {"full_name": str((r or {}).get("full_name") or relay_full),
                      "url": str((r or {}).get("html_url") or "https://github.com/%s" % relay_full),
                      "visibility": "private", "branch": R.BRANCH_DEFAULT}

        p = self.ensure_repo(self.pages_name, False, "gt phone relay: the static phone page (GitHub Pages)")
        branch = self.ensure_file(self.pages_name, p, "index.html", page, update=True, emails=emails)
        for name, data in extras:                       # an image is not text: its MANIFEST hash is its check
            self.ensure_file(self.pages_name, p, name, data, update=True,
                             emails=None if name.endswith(".png") else emails)
        self.ensure_file(self.pages_name, p, "README.md", PAGES_README, update=True, emails=emails)
        if p is not None and not self.gh.dry:
            p = self.repo(self.pages_name) or p           # the first commit may have set the default branch
            branch = str(p.get("default_branch") or branch)
        url = self.ensure_pages(self.pages_name, p, branch)
        self.pages = {"full_name": str((p or {}).get("full_name") or pages_full),
                      "url": str((p or {}).get("html_url") or "https://github.com/%s" % pages_full),
                      "visibility": "public", "pages_url": url, "pages_branch": branch}

    def next_steps(self):
        relay = os.path.join(HERE, "gt_phone_relay.py")
        full = self.relay.get("full_name", "%s/%s" % (self.owner, self.relay_name))
        return [
            "Important: " + ORIGIN_WARNING + ".",
            "In a plain terminal on the HOME Mac (each asks for Touch ID):",
            "  python3 %s setup --home-mac --repo %s --page-url %s --create-branch"
            % (relay, full, self.pages.get("pages_url", "")),
            "  python3 %s set phone_relay on" % gt_settings_path(self.module_dir),
            "  python3 %s on" % relay,
            "  python3 %s pair" % relay,
            "The phone's token (GitHub has no API to make one; never paste it on the Mac or in a chat):",
            "  1. Open %s (Settings > Developer settings > Personal access tokens > Fine-grained tokens)."
            % TOKEN_URL,
            "  2. Name: gt phone relay. Expiration: 90 days or less. Resource owner: %s." % self.owner,
            "  3. Repository access: Only select repositories > %s (that one only)." % full,
            "  4. Repository permissions: Contents > Read and write (Metadata read-only is added by GitHub). "
            "Nothing else.",
            "  5. Generate it, and paste it into the phone page when it asks: it stays in the phone's browser.",
        ]


def write_record(home, run):
    R._ensure(home)
    rec = {"v": 1, "updated_at": int(time.time()),
           "relay": {k: run.relay[k] for k in ("full_name", "url", "visibility", "branch")},
           "pages": {k: run.pages[k] for k in ("full_name", "url", "visibility", "pages_url", "pages_branch")}}
    R._write_private(record_path(home), json.dumps(rec, sort_keys=True, indent=1) + "\n")


def read_record(home):
    try:
        raw = R._read_private(record_path(home))
        return json.loads(raw.decode("utf-8")) if raw else None
    except (R.Refused, ValueError, UnicodeDecodeError):
        return None


def main(argv=None, out=None):
    out = out or sys.stdout
    p = argparse.ArgumentParser(prog="gt_phone_repos.py", description="Make the phone relay's two GitHub "
                                "repositories (private relay, public pages), idempotently. plan changes nothing.")
    p.add_argument("cmd", nargs="?", default="plan", choices=("plan", "apply", "status"))
    p.add_argument("--owner", help="GitHub user or organisation (default: the gh login)")
    p.add_argument("--relay-name", default=RELAY_DEFAULT, help="the private relay repository's name")
    p.add_argument("--pages-name", default=PAGES_DEFAULT, help="the public pages repository's name")
    p.add_argument("--json", action="store_true", help="print one JSON document")
    p.add_argument("--module-dir", default=os.path.dirname(HERE), help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    home = os.path.expanduser("~")
    owner = a.owner
    if a.cmd == "status" and not owner:
        rec = read_record(home) or {}
        full = str((rec.get("relay") or {}).get("full_name") or "")
        if "/" in full:
            owner = full.split("/", 1)[0]
            a.relay_name = full.split("/", 1)[1]
            a.pages_name = str((rec.get("pages") or {}).get("full_name") or "/" + a.pages_name).split("/", 1)[1]
    run = Run(Gh(dry=True), home, owner, a.relay_name, a.pages_name, a.module_dir)
    rc, error = 0, None
    try:
        origin = home_origin(home)
        page = published_page(module_files(a.module_dir), origin)
        named = ["the published page connects to GitHub and %s: that home server's name is readable in the public "
                 "pages repository" % origin] if origin else []
        run.notes.extend(named)
        run.go(page)                                    # every check, no change: plan, status and apply's gate
        if a.cmd == "apply":
            run2 = Run(Gh(dry=False), home, owner, a.relay_name, a.pages_name, a.module_dir)
            run2.notes.extend(named)
            run2.go(page)
            run = run2
            write_record(home, run)
    except Refused as exc:
        rc, error = exc.rc, str(exc)
    except GhFailed as exc:
        rc, error = 4, str(exc)
    doc = {"ok": rc == 0, "cmd": a.cmd, "steps": run.steps, "relay": run.relay, "pages": run.pages,
           "notes": run.notes, "origin_warning": ORIGIN_WARNING}
    if error:
        doc["error"] = error
    if a.cmd == "status":
        doc["record"] = read_record(home)
    if rc == 0 and a.cmd == "apply":
        doc["next"] = run.next_steps()
    if a.json:
        out.write(json.dumps(doc, indent=1, sort_keys=True) + "\n")
        return rc
    title = {"plan": "plan (dry run: nothing is changed)", "apply": "apply", "status": "status (read only)"}[a.cmd]
    out.write("gt phone repositories: %s\n" % title)
    out.write("important: %s.\n" % ORIGIN_WARNING)
    for s in run.steps:
        out.write("  %-10s %s\n" % (s["state"], s["what"]))
    for n in run.notes:
        out.write("note: %s\n" % n)
    if a.cmd == "status":
        out.write("record: %s\n" % (record_path(home) if doc["record"] else "none yet (apply writes it)"))
    if error:
        sys.stderr.write("gt_phone_repos: %s\n" % error)
        return rc
    if a.cmd == "plan":
        todo = [s for s in run.steps if s["state"] not in ("ok", "exists", "differs, left as it is")]
        out.write("%d change(s) to make; run `%s apply` to make them\n" % (len(todo), os.path.join(HERE, "gt_phone_repos.py"))
                  if todo else "nothing to change\n")
    if a.cmd == "apply":
        out.write("\nPages URL:        %s\nRelay repository: %s\nRecorded in:      %s\n\n" % (
            run.pages["pages_url"], run.relay["full_name"], record_path(home)))
        out.write("\n".join(run.next_steps()) + "\n")
    return rc


if __name__ == "__main__":
    sys.exit(main())
