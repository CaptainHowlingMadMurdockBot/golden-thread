#!/usr/bin/env python3
"""gt_grant -- let one command through for a while: once, N minutes, N hours, or forever (0.21.0).

    gt_grant.py add PATTERN once|<N>m|<N>h|forever   write the grant (needs YOU, in a terminal)
    gt_grant.py list                                 live grants with the time left
    gt_grant.py revoke ID                            end one now
    gt_grant.py sweep [--hook]                       end what has expired (SessionStart)
    gt_grant.py gate --hook                          PreToolUse: ask again once a grant has ended
    gt_grant.py spend --hook                         PostToolUse / PostToolUseFailure: log each use;
                                                     spend a `once` (a failed run spends it too)
    gt_grant.py denied --hook                        PermissionDenied: tell the user the cure

WHY. A refusal ("the user can add a permission rule") is right, and a hand-written rule that
lasts forever is the wrong cure for a one-off. A grant is the middle: a real Claude Code
permission rule, with a lifetime. `/gt:gt-settings lockdown <level>` is the broad switch; this is
the exception for one command.

HOW (decision D1). A grant is an `allow` rule in ~/.claude/settings.json, recorded with its
`expires_at` in gt_lockdown's ownership state (~/.claude/golden-thread/lockdown/state.json). Four
things end it: the session-start sweep, the PreToolUse gate (on every call it ends EVERY grant whose
clock has passed, and makes Claude Code ASK again for a call an ended grant covered; it never says
"allow"), the spend for `once` (PostToolUse and PostToolUseFailure: a run that failed used it too),
and `revoke`. An ended grant leaves a tombstone for an hour, so the gate keeps asking while Claude
Code may still hold the old settings. gt's guards only ever tighten: nothing here emits an allow
decision. `forever` is a plain allow rule that survives gt being uninstalled; settings.json is backed
up before every change. The gate and the spend are wired for Bash, so `once` and timed grants are
for Bash commands only; a rule for another tool (Edit, Read, WebFetch, an MCP tool) is `forever`.

WHO. Grants are the user's to give. `add` needs a terminal (an agent's shell has none); it shows a
code on /dev/tty that must be typed back, every time (stdin and stderr terminals; a speed bump only:
a pseudo-terminal driver can pass it; POSIX only, Windows has no /dev/tty); and it asks gt unlock's
own client, in this process, for a fresh confirmation naming the rule and duration (a no-op only
while unlock is off). No environment variable names the confirming program, sets the clock, or
waives the code (the 0.23.0 review removed the grant-unlock override, the GT_GRANT_NOW clock and the
scratch-home exemption, which was judged from one path and written through another): tests pass
now= and inject has_terminal and the code. It refuses what no grant may cover: a LOTR consent-tier
op, a whole tool ("Bash") or any spelling of one (`* *`, `Bash(*:*)`), an interpreter prefix
(`python3*`, `bash*`, `env*`, `xargs*`: any command at all), a credential or protected path in any
spelling (~, //absolute, case, `..`, a glob: ~/.ssh, ~/.aws, ~/.gnupg, ~/.config/gh, .env, key
files, ~/.claude), and a path or domain pattern that is only wildcards -- the lockdown level
`insecure` is the way to those, chosen on purpose. Honest limit: matching here is an approximation
of Claude Code's own (each part of a compound command, a prefix for `Bash(x:*)`, a glob for paths);
the rule in settings.json is what Claude Code enforces, and this tool only decides when to take it
out.

Every use is one line in ~/.claude/golden-thread/lockdown/log.jsonl: the grant, its rule, a hash of
the command (never the command, which may carry a secret). Stdlib only. Exit: 0 ok, 1 refused,
2 usage. Hooks fail open and silent.
"""
import fnmatch
import hashlib
import json
import os
import posixpath
import re
import shlex
import sys
import time
import uuid
from contextlib import contextmanager

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import gt_tty  # noqa: E402  (has_terminal: NUL is not a terminal on Windows)



class _LazyLockdown(object):
    """gt_lockdown, imported on first use: the PreToolUse / PostToolUse hooks run on every Bash
    call and must cost nothing when no grant exists."""

    def __getattr__(self, name):
        import gt_lockdown
        return getattr(gt_lockdown, name)


ld = _LazyLockdown()

ONCE_TTL_S = 3600                     # a `once` nobody spent is not left standing
MAX_TIMED_S = 7 * 24 * 3600
_DUR_RE = re.compile(r"^([1-9][0-9]*)([mh])$")


class GrantError(Exception):
    pass


def _now(now=None):
    """The clock: `now` when a caller (a test) passes it, else the real time. No environment variable sets it
    (0.23.0 review): one would let `add 30m` write an expiry years away, a forever grant nobody agreed to."""
    return time.time() if now is None else float(now)


# ------------------------------------------------------------------ parsing
def parse_duration(text):
    """-> ("once", None) | ("timed", seconds) | ("forever", None). ValueError otherwise."""
    t = (text or "").strip().lower()
    if t in ("once", "forever"):
        return t, None
    m = _DUR_RE.match(t)
    if not m:
        raise ValueError("duration %r: use once, <N>m, <N>h or forever" % (text,))
    secs = int(m.group(1)) * (60 if m.group(2) == "m" else 3600)
    if secs > MAX_TIMED_S:
        raise ValueError("duration %r is over 7 days; use forever if you mean it" % (text,))
    return "timed", secs


def pattern_to_rule(pattern):
    """A command pattern (or an explicit rule) -> a Claude Code permission rule. ValueError if
    it is malformed or too broad for a grant."""
    p = (pattern or "").strip()
    if not p or "\n" in p or "\r" in p:
        raise ValueError("a grant needs one non-empty line")
    if p in ld._BARE_TOOLS:
        raise ValueError("%r covers a whole tool; that is a lockdown level (insecure), not a "
                         "grant" % pattern)
    if re.match(r"^[A-Za-z][A-Za-z0-9_.\-]*\(.+\)$", p) or p.startswith("mcp__"):
        rule = p                                            # already a rule
    else:
        if "(" in p or ")" in p:
            raise ValueError("a command pattern cannot contain parentheses; write the rule "
                             "yourself, e.g. Bash(...)")
        if p.endswith("*"):
            prefix = p[:-1].rstrip().rstrip(":")
            if not prefix:
                raise ValueError("a grant for every command is the `insecure` lockdown level, "
                                 "not a grant: gt_settings.py set lockdown insecure")
            rule = "Bash(%s:*)" % prefix
        else:
            rule = "Bash(%s)" % p
    if rule in ld._BARE_TOOLS or re.match(r"^[A-Za-z]+\((\*|:\*|\*\*)?\)$", rule) \
            or rule in ("Bash(*)", "Bash(:*)", "Edit(*)", "Edit(**)"):
        raise ValueError("%r covers a whole tool; that is a lockdown level (insecure), not a "
                         "grant" % pattern)
    if ld._is_consent_allow(rule):
        raise ValueError("%s is a consent-tier op; those always ask and cannot be granted" % rule)
    why = ld._judge_rule(rule, "allow", "insecure") or _too_broad(rule)
    if why:
        raise ValueError(why)
    return rule


# What a grant may not widen to (0.23.0 review, M5). Each check refuses; none rewrites the pattern.
# An interpreter or launcher runs whatever follows it, so `python3*` is every command there is.
_INTERPRETERS = ("python", "python2", "python3", "pypy", "pypy3", "bash", "sh", "zsh", "dash", "ksh", "csh",
                 "tcsh", "fish", "env", "xargs", "sudo", "doas", "su", "nohup", "exec", "eval", "command",
                 "builtin", "time", "nice", "timeout", "watch", "node", "nodejs", "deno", "bun", "perl", "ruby",
                 "php", "lua", "osascript", "pwsh", "powershell", "cmd", "busybox",
                 # launchers that run whatever follows them (0.23.0 recheck)
                 "source", "npx", "uvx", "bunx", "pnpx", "caffeinate", "arch", "xcrun", "script", "tmux", "screen",
                 "setsid", "stdbuf", "flock", "expect", "unbuffer")
# a tool whose OWN flags run any command (0.23.0 recheck r15): git -c alias.x='!cmd', git fetch --upload-pack=,
# make --eval, find -exec, awk system(), ssh -o ProxyCommand=, open -a, docker run. Refused BARE (the tool and a
# wildcard); naming a concrete subcommand (`git status *`, `make test *`) stays allowed.
_BARE_CHANNELS = ("git", "find", "awk", "gawk", "mawk", "nawk", "ssh", "make", "gmake", "open", "docker", "podman",
                  "perl", "ruby", "node", "php", "lua")
# a tool whose subcommand runs whatever follows it: `uv run *` is every command, `uv pip list` is not
_LAUNCH_SUB = {"uv": ("run", "tool"), "pipx": ("run",), "npm": ("exec",), "pnpm": ("dlx", "exec"), "yarn": ("dlx",)}
_STDIN_NAMES = re.compile(r"^(?:-|/dev/stdin|/dev/fd/.*|/proc/self/fd/.*)$")
_GLOB = re.compile(r"[*?\[]")
_INTERP_RE = re.compile(r"^(?:%s)(?:[0-9.]*)(?:\.exe)?$" % "|".join(map(re.escape, _INTERPRETERS)))
_PATH_TOOLS = ("Read", "Edit", "Write", "MultiEdit", "NotebookEdit", "NotebookRead", "Glob", "Grep")
# Path components no grant may name, compared case-folded: the credential paths core denies to the Read tool
# (ssh, cloud, gpg, gh, .env, key files) and ~/.claude itself (settings.json, gt's own state, Claude Code's login).
_SENSITIVE_PARTS = (".ssh", ".aws", ".gnupg", ".claude", ".env*", "id_rsa*", "id_dsa*", "id_ecdsa*",
                    "id_ed25519*", ".credentials.json",
                    # credential stores, start-up and hook files (0.23.0 recheck)
                    ".netrc", ".git-credentials", ".kube", ".docker", "gcloud", ".npmrc", ".pypirc", "gt-aiproxy",
                    "gt-ai-translator", "gt-lotr", "keychains", ".zshrc", ".zprofile", ".zshenv", ".zlogin",
                    ".bashrc", ".bash_profile", ".profile", "launchagents", "launchdaemons", ".gitconfig", ".git",
                    ".mcp.json")
_SENSITIVE_TAILS = (".ssh/id_rsa", ".aws/credentials", ".gnupg/x", ".config/gh/hosts.yml",
                    ".claude/settings.json", ".claude/.credentials.json", ".claude/claude.md",
                    ".claude/golden-thread/x", ".claude/golden-thread/hooks/x.py", ".claude/golden-thread/x.json",
                    ".claude/golden-thread/x.md", ".claude/agents/x.md", ".claude/skills/x/skill.md",
                    ".claude/hooks/x.sh", "p/.env", ".netrc", ".git-credentials", ".kube/config",
                    ".docker/config.json", ".config/gcloud/x", ".npmrc", ".config/gt-aiproxy/x", ".config/gt-lotr/x",
                    "library/keychains/x", ".zshrc", ".zprofile", ".bashrc", "library/launchagents/x.plist",
                    ".gitconfig", "p/.git/hooks/pre-commit", "p/.mcp.json")


def _bash_too_broad(pat):
    """A Bash rule whose fixed part (before its first * ? [ or its :*) is empty or names no command, or is an
    interpreter or launcher with nothing naming what it runs."""
    body = pat[:-2] if pat.endswith(":*") else pat
    m = _GLOB.search(body)
    if not (pat.endswith(":*") or m):
        return None
    fixed = body[:m.start()] if m else body
    words = fixed.split()
    if not words or not re.search(r"[A-Za-z0-9]", words[0]):
        return "Bash(%s) matches every command; that is the `insecure` lockdown level, not a grant" % pat
    first, rest = words[0].rsplit("/", 1)[-1].lower(), words[1:]
    launcher = bool(_INTERP_RE.match(first))
    if first in _LAUNCH_SUB and rest and rest[0].lower() in _LAUNCH_SUB[first]:
        launcher, rest = True, rest[1:]
    if len(words) == 1 and (first in _BARE_CHANNELS
                            or (not fixed.endswith(" ") and any(n.startswith(first) for n in _BARE_CHANNELS))):
        return ("Bash(%s) is %s followed by anything, and its own flags run any command (git -c alias, find -exec, "
                "awk system(), ssh -o ProxyCommand, make --eval); grant the subcommand you mean (e.g. `%s status *`)"
                % (pat, first, first))
    if not launcher and len(words) == 1 and not fixed.endswith(" "):
        launcher = any(n.startswith(first) for n in _INTERPRETERS)      # `py*` may be `python3 ...`
    if launcher:
        naming = [w for w in rest if not w.startswith("-") and "=" not in w and re.search(r"[A-Za-z0-9]", w)
                  and not _INTERP_RE.match(w.rsplit("/", 1)[-1].lower()) and not _STDIN_NAMES.match(w)]
        if not naming:
            return ("Bash(%s) is an interpreter or launcher followed by anything, which runs every command; grant "
                    "the script or module it runs (e.g. `python3 tools/x.py *`)" % pat)
    return None


def _homes():
    out = {os.path.expanduser("~")}
    try:
        import pwd
        out.add(pwd.getpwuid(os.getuid()).pw_dir)
    except Exception:                                    # noqa: BLE001 - Windows: no pwd
        pass
    out.update(("/users/u", "/home/u", "/root", "/var/root"))
    return sorted(h.replace("\\", "/").rstrip("/").lower() for h in out if h)


def _path_forms(pat):
    """A path-rule pattern -> the absolute, case-folded, `..`-resolved forms it can mean. Claude Code reads
    `//x` as absolute, `~/x` as the home, `/x` as relative to the settings file (here ~/.claude), and anything
    else as relative to the working folder, which may be any folder -- the home included."""
    p = pat.strip().replace("\\", "/")
    homes = _homes()
    if p.startswith("//"):
        raw = [p[1:]]
    elif p.startswith("~"):
        raw = [h + p[1:] for h in homes]
    elif p.startswith("/"):
        raw = [p] + [h + "/.claude" + p for h in homes]           # absolute, or settings-relative
    else:
        rel = p[2:] if p.startswith("./") else p
        raw = ["*/" + rel] + [h + "/" + rel for h in homes]
    return [posixpath.normpath(r.lower()) for r in raw]


def _path_too_broad(tool, pat):
    head = pat.strip().replace("\\", "/")
    head = head[2:] if head.startswith("./") else head
    if head.startswith("*"):
        return ("%s(%s) starts with a wildcard, so it reaches every folder (~/.claude and key files included); "
                "name the folder" % (tool, pat))
    for form in _path_forms(pat):
        stem = re.sub(r"(/\*\*|/\*|\*\*|\*)+$", "", form)
        if stem in ("", "/", ".", "*") or stem in _homes():
            return "%s(%s) covers a whole folder tree at its root; that is a lockdown level, not a grant" % (tool, pat)
        parts = [x for x in form.split("/") if x]
        for part in parts:
            if part in ("*", "**"):
                continue
            for s in _SENSITIVE_PARTS:
                if fnmatch.fnmatchcase(part, s) or fnmatch.fnmatchcase(s.rstrip("*"), part):
                    return ("%s(%s) reaches a credential or protected path (%s); no grant covers those"
                            % (tool, pat, s.rstrip("*")))
        for h in _homes():
            for tail in _SENSITIVE_TAILS:
                if fnmatch.fnmatchcase(h + "/" + tail, form) or (
                        tail.startswith(".config/gh/") and (form + "/").startswith(h + "/.config/gh/")):
                    return ("%s(%s) reaches a credential or protected path (~/%s); no grant covers those"
                            % (tool, pat, tail))
    return None


def _too_broad(rule):
    """-> why `rule` is too broad for a grant, or None."""
    base, pat = ld._split_rule(rule)
    if base.startswith("mcp__") and not base[5:].replace("*", "").replace("_", ""):
        return "%s covers every MCP tool; no grant covers that" % rule
    if pat is None:
        return None
    if base == "Bash":
        return _bash_too_broad(pat)
    if base in _PATH_TOOLS:
        return _path_too_broad(base, pat)
    bare = pat[len("domain:"):] if pat.startswith("domain:") else pat
    if not re.sub(r"[*.:/\s]", "", bare):
        return "%s matches everything; no grant covers that" % rule
    if "*" in bare and "." not in bare.lstrip("*").lstrip("."):
        return "%s matches every site under a whole top-level domain; name the site" % rule
    return None


# ------------------------------------------------------------------ matching
_SUBST = re.compile(r"\$\(([^()]*)\)|`([^`]*)`")


def _words(seg_tokens):
    """One simple command's words -> its normal form: no ( ) { }, no leading VAR=value, single spaces."""
    w = [t for t in seg_tokens if t not in ("(", ")", "{", "}")]
    while w and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w[0]):
        w = w[1:]
    return " ".join(w)


_FD_DUP = re.compile(r"(?<!\S)\d*[<>]&[\d-]+(?!\S)")


def _split_simple(line):
    line = _FD_DUP.sub(" ", line)                       # 2>&1 is not a command separator
    try:
        lex = shlex.shlex(line, posix=True, punctuation_chars=";&|()")
        lex.whitespace_split = True
        toks = list(lex)
    except ValueError:                                   # unbalanced quotes: a rough split, never a refusal
        return [_words(s.split()) for s in re.split(r"&&|\|\||[;&|()]", line.split(" #")[0])]
    out, cur = [], []
    for t in toks:
        if t and set(t) <= set(";&|"):
            out.append(_words(cur))
            cur = []
        else:
            cur.append(t)
    out.append(_words(cur))
    return out


def _segments(cmd):
    """The simple commands Claude Code checks one by one, each in a normal form: a compound command split at
    && || ; | &, newlines and $( ) / backtick substitutions; quotes, comments, leading VAR=value and repeated
    spaces dropped; the whole line (spaces collapsed) too. An approximation, never a refusal."""
    cmd = cmd or ""
    texts = [_SUBST.sub(" _ ", cmd)] + [a or b for a, b in _SUBST.findall(cmd)]
    segs = []
    for text in texts:
        for line in text.splitlines():
            segs.extend(_split_simple(line))
    segs.append(" ".join(cmd.split()))
    out = []
    for s in segs:
        if s and s not in out:
            out.append(s)
    return out


def _bash_pat_matches(pat, cmd):
    if pat is None:
        return True
    pat = " ".join(pat.split()) if not pat.endswith(":*") else " ".join(pat[:-2].split()) + ":*"
    if pat.endswith(":*"):
        pre = pat[:-2]
        return cmd == pre or cmd.startswith(pre)
    if "*" in pat:
        return fnmatch.fnmatchcase(cmd, pat)
    return cmd == pat


def _rule_covers_segment(rule, seg):
    base, pat = ld._split_rule(rule)
    return base == "Bash" and _bash_pat_matches(pat, seg)


def rule_matches(rule, tool, tool_input):
    """Does the permission rule `rule` cover this tool call, or (Bash) any simple command in it? An
    approximation of Claude Code's own matching (see the header), good enough to decide when to take a grant
    out, spend a `once`, or ask again."""
    base, pat = ld._split_rule(rule)
    if not tool or base != tool:
        return False
    if pat is None:
        return True
    if tool == "Bash":
        return any(_bash_pat_matches(pat, s) for s in _segments((tool_input or {}).get("command")))
    path = (tool_input or {}).get("file_path") or (tool_input or {}).get("path") or ""
    return bool(path) and (fnmatch.fnmatchcase(path, pat) or fnmatch.fnmatchcase(path, pat + "*"))


def _all_covered(rules, tool, tool_input, only=None):
    """True when `rules` cover the call: for Bash, every simple command in it (or every one `only` matches)."""
    if tool != "Bash":
        return any(rule_matches(r, tool, tool_input) for r in rules)
    segs = _segments((tool_input or {}).get("command"))
    if only is not None:
        segs = [s for s in segs if any(_rule_covers_segment(o, s) for o in only)]
    return bool(segs) and all(any(_rule_covers_segment(r, s) for r in rules) for s in segs)


def _payload_call(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("tool_name"), str):
        return None
    ti = payload.get("tool_input")
    return payload["tool_name"], ti if isinstance(ti, dict) else {}


def _allow_rules(h=None):
    try:
        d = ld.sb.load_settings(h)
    except Exception:                                    # noqa: BLE001
        return []
    perms = d.get("permissions") if isinstance(d, dict) else None
    lst = perms.get("allow") if isinstance(perms, dict) else None
    return [r for r in lst if isinstance(r, str)] if isinstance(lst, list) else []


# ------------------------------------------------------------------ the verbs
def check_kind(rule, kind):
    """`once` and timed grants are for Bash only (0.23.0 review, M2): the gate and the spend that end them are
    wired for Bash, so for another tool such a grant would never end mid-session. ValueError otherwise."""
    if kind != "forever" and ld._split_rule(rule)[0] != "Bash":
        raise ValueError("%s is not a Bash command: a grant for it can only be `forever` (once and timed grants "
                         "end through Bash-only hooks). Grant it forever and revoke it when you are done, or "
                         "choose a lockdown level." % rule)


def _project_root(path):
    """-> the project a folder belongs to: its nearest ancestor holding .git (a folder or a file), else the folder
    itself, links resolved. None for no path."""
    if not isinstance(path, str) or not path:
        return None
    p = os.path.realpath(path)
    cur = p
    while True:
        if os.path.exists(os.path.join(cur, ".git")):
            return cur
        nxt = os.path.dirname(cur)
        if nxt == cur:
            return p
        cur = nxt


def _context(payload):
    """-> (session, project) of the call: the payload's session_id (a subagent's calls carry its parent's), and the
    session's project from CLAUDE_PROJECT_DIR (set by Claude Code for hooks; a `cd` does not move it), as a
    project root. Either is None when unknown."""
    sid = payload.get("session_id") if isinstance(payload, dict) else None
    proj = os.environ.get("CLAUDE_PROJECT_DIR")
    return (sid if isinstance(sid, str) and sid else None, _project_root(proj) if proj else None)


def _binds(g, ctx):
    """May grant `g` cover a call made in `ctx` (0.23.0 review, L6; owner: yes)? A `forever` grant is a plain
    user-level rule: always. A `once` or timed grant: only in the project it was made in (when it recorded one)
    and, when it was made from inside a Claude Code session, only in that session. Unknown context fails."""
    if g.get("kind") == "forever" or g.get("virtual"):
        return True
    sid, proj = ctx
    if g.get("project") and g["project"] != proj:
        return False
    if g.get("created_by_session") and g["created_by_session"] != sid:
        return False
    return True


def add(pattern, duration, h=None, now=None, session=None, token=None, project=None):
    """Write a grant. `project` (a folder; recorded as its project root) and `session` (a Claude Code session id)
    bind a `once` or timed grant to where it was made (see _binds); the CLI passes the folder it ran in and
    $CLAUDE_CODE_SESSION_ID."""
    kind, secs = parse_duration(duration)
    rule = pattern_to_rule(pattern)
    check_kind(rule, kind)
    # Single-use token (item #32): paranoid.action_tokens.grant_add. Bound to the pattern. Nothing
    # is required, and nothing changes, while the setting is off.
    import gt_action_token as AT
    try:
        AT.check("grant_add", token, pattern.strip(), None, session=session, h=h)
    except AT.TokenError as e:
        raise ValueError("%s (%s)%s" % (e.message, e.code, "".join("\n  " + x for x in e.hints)))
    t = _now(now)
    g = {"id": uuid.uuid4().hex[:8], "pattern": pattern.strip(), "rule": rule, "kind": kind,
         "created_at": t, "expires_at": None, "uses_left": None}
    if kind == "timed":
        g["expires_at"] = t + secs
    elif kind == "once":
        g["uses_left"] = 1
        g["expires_at"] = t + ONCE_TTL_S
    if session:
        g["created_by_session"] = session
    if project:
        g["project"] = _project_root(project)
    try:
        return ld.grant_add(g, h)
    except ld.LockdownError as e:
        raise ValueError(str(e))


def list_grants(h=None, now=None):
    t = _now(now)
    rows = []
    for gid, g in sorted(ld.grants(h).items(), key=lambda kv: kv[1].get("created_at") or 0):
        exp = g.get("expires_at")
        rows.append({"id": gid, "pattern": g.get("pattern"), "rule": g.get("rule"),
                     "kind": g.get("kind"), "expires_at": exp,
                     "remaining_s": None if (exp is None or g.get("kind") == "forever")
                     else max(0, int(exp - t)),
                     "uses_left": g.get("uses_left"), "active": ld.grant_active(g, t)})
    return rows


def format_list(rows, now=None):
    if not rows:
        return "no grants"
    out = []
    for r in rows:
        if r["kind"] == "forever":
            left = "forever"
        elif r["kind"] == "once":
            left = "once, %dm left" % ((r["remaining_s"] or 0) // 60) if r["active"] else "spent"
        else:
            left = "%dm left" % ((r["remaining_s"] or 0) // 60) if r["active"] else "ended"
        out.append("%-8s %-40s %s" % (r["id"], r["pattern"], left))
    return "\n".join(out)


def revoke(gid, h=None, now=None):
    ids = [k for k in ld.grants(h) if k == gid] or [k for k in ld.grants(h) if k.startswith(gid)]
    if len(ids) != 1 or not gid:
        raise KeyError(gid)
    return ld.grant_remove(ids[0], h, why="revoked", now=_now(now))


def sweep(h=None, now=None, plugin_root=None):
    return ld.sweep(h, plugin_root, now=_now(now))


def is_granted(payload, h=None, now=None):
    """Is there a grant still in force that covers this call?"""
    call = _payload_call(payload)
    if not call:
        return False
    t = _now(now)
    ctx = _context(payload)
    return any(ld.grant_active(g, t) and _binds(g, ctx) and rule_matches(g["rule"], *call)
               for g in ld.grants(h).values())


def spend(payload, h=None, now=None):
    """After a call that ran: log each grant that covered it, and spend a `once`. -> [spent ids]"""
    call = _payload_call(payload)
    if not call:
        return []
    t = _now(now)
    digest = hashlib.sha256(json.dumps(call[1], sort_keys=True).encode("utf-8")).hexdigest()[:12]
    spent = []
    ctx = _context(payload)
    for gid, g in sorted(ld.grants(h).items()):
        if not (ld.grant_active(g, t) and _binds(g, ctx) and rule_matches(g["rule"], *call)):
            continue
        ld._log({"grant_use": gid, "rule": g["rule"], "tool": call[0], "cmd_sha": digest}, h)
        if g.get("uses_left") is not None:
            left = g["uses_left"] - 1
            if left <= 0:
                ld.grant_remove(gid, h, why="spent", now=t)
                spent.append(gid)
            else:
                st = ld.load_state(h)
                st["grants"][gid]["uses_left"] = left
                ld.sb._atomic_write(ld.state_path(h), json.dumps(st, indent=2, sort_keys=True) + "\n")
    release(payload, h)
    return spent


# A `once` grant is RESERVED at PreToolUse and spent at PostToolUse or PostToolUseFailure (0.22.0, review
# A5). Without the reservation two parallel calls both passed the allow rule before either was spent, so one
# `once` covered two commands. The reservation lives in its own file under a lock (parallel hooks are
# separate processes) and lapses after RESERVE_TTL_S, because a call that something else denied never
# reaches either Post hook; a PermissionDenied for the call releases it at once. It outlasts the Bash tool's
# 600 s maximum (0.23.0 review, L3): a long run kept its `once` from a parallel call only for 120 s.
RESERVE_TTL_S = 660


def _res_path(h=None):
    return os.path.join(ld._dir(h), "reservations.json")


@contextmanager
def _res_lock(h=None, wait=2.0):
    """Yield True when the lock is held, False when it could not be taken (then: no reservation, the
    behaviour from before 0.22.0, never a refusal). A lock older than 10 s is stale and broken."""
    path = _res_path(h) + ".lock"
    fd = None
    try:
        ld._private_dir(os.path.dirname(path))
    except OSError:
        yield False
        return
    deadline = time.time() + wait
    while True:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
            break
        except FileExistsError:
            try:
                if time.time() - os.stat(path).st_mtime > 10:
                    os.unlink(path)
                    continue
            except OSError:
                pass
            if time.time() > deadline:
                break
            time.sleep(0.01)
        except OSError:
            break
    try:
        yield fd is not None
    finally:
        if fd is not None:
            os.close(fd)
            try:
                os.unlink(path)
            except OSError:
                pass


def _res_read(h=None):
    try:
        with open(_res_path(h), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _res_write(res, h=None):
    ld.sb._atomic_write(_res_path(h), json.dumps(res, indent=1, sort_keys=True) + "\n")


def reserve(payload, h=None, now=None):
    """Reserve the `once` grant(s) this call needs for its tool_use_id. -> the grant a still-running
    parallel call already holds (the caller denies), or None (go ahead). A call without an id, or
    one no `once` grant covers, is never held up."""
    call = _payload_call(payload)
    uid = payload.get("tool_use_id") if isinstance(payload, dict) else None
    if not call or not isinstance(uid, str) or not uid:
        return None
    t = _now(now)
    ctx = _context(payload)
    once = [(gid, g) for gid, g in ld.grants(h).items()
            if g.get("uses_left") is not None and ld.grant_active(g, t) and _binds(g, ctx)
            and rule_matches(g["rule"], *call)]
    if not once:
        return None
    with _res_lock(h) as held:
        if not held:
            return None
        res = {k: v for k, v in _res_read(h).items()
               if isinstance(v, dict) and t - (v.get("at") or 0) < RESERVE_TTL_S}
        for gid, g in once:
            r = res.get(gid)
            if r and r.get("by") != uid:
                return g
        for gid, _g in once:
            res[gid] = {"by": uid, "at": t}
        _res_write(res, h)
    return None


def release(payload, h=None):
    """A call that will not run (denied): give back what it reserved."""
    uid = payload.get("tool_use_id") if isinstance(payload, dict) else None
    if not isinstance(uid, str) or not uid:
        return
    with _res_lock(h) as held:
        if held:
            res = _res_read(h)
            keep = {k: v for k, v in res.items() if not (isinstance(v, dict) and v.get("by") == uid)}
            if keep != res:
                _res_write(keep, h)


def _project_allow_rules():
    """Allow rules of the session's project (.claude/settings.json and settings.local.json under
    CLAUDE_PROJECT_DIR): a rule there allows the call whatever gt's own grant did. Never the payload's cwd, which
    a `cd` moves (0.23.0 review, N3)."""
    out = []
    cwd = os.environ.get("CLAUDE_PROJECT_DIR")
    if not isinstance(cwd, str) or not os.path.isabs(cwd):
        return out
    for name in ("settings.json", "settings.local.json"):
        d = ld.sb._read_json(os.path.join(cwd, ".claude", name), None)
        perms = d.get("permissions") if isinstance(d, dict) else None
        lst = perms.get("allow") if isinstance(perms, dict) else None
        out.extend(r for r in lst or [] if isinstance(r, str))
    return out


_WHY_WORD = {"expired": "expired", "spent": "been used", "revoked": "been revoked"}


def gate(payload, h=None, now=None):
    """PreToolUse. First, a `once` grant another running call has reserved is not available to this one.
    Then every grant whose clock has passed is ended, whatever this call is (0.23.0 review, M3), each leaving
    a tombstone. A call that an ended grant covered -- any simple command in it -- or that a live grant covers
    only by its rule while the grant is bound to another project or session (L6) is asked again, unless another
    rule still allows every part those grants covered. -> a hook output dict, or None. Never "allow"."""
    call = _payload_call(payload)
    if not call:
        return None
    t = _now(now)
    busy = reserve(payload, h, now)
    if busy:
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": "the once grant for %s is already in use by another call that "
            "has not finished; a `once` covers one command. Run this one after it, or grant it again."
            % busy.get("pattern")}}
    stuck = []                                   # N6: ended, but gt cannot take the rule out (a link at ~/.claude)
    for gid, g in ld.grants(h).items():
        if not g.get("virtual") and not ld.grant_active(g, t):
            try:
                ld.grant_remove(gid, h, why="expired" if (g.get("expires_at") is not None
                                                          and t >= g["expires_at"]) else "spent", now=t)
            except ld.LockdownError as e:
                stuck.append((g, str(e)))
    stuck = [(g, why) for g, why in stuck if rule_matches(g["rule"], *call)]
    ctx = _context(payload)
    live = {gid: g for gid, g in ld.grants(h).items() if not g.get("virtual") and ld.grant_active(g, t)}
    foreign = [g for g in live.values() if not _binds(g, ctx) and rule_matches(g["rule"], *call)]
    hit = [e for e in ld.ended(h, t).values() if isinstance(e.get("rule"), str) and rule_matches(e["rule"], *call)]
    if not hit and not foreign and not stuck:
        return None
    # what may still allow the call: the settings' rules, the session project's, but not a rule that only a
    # grant bound elsewhere put there (a level's rule, the user's own copy or a grant bound here still counts)
    st = ld.load_state(h)
    kept = set((st.get("added") or {}).get("permissions.allow") or [])
    kept |= {g["rule"] for g in live.values() if _binds(g, ctx) or g.get("preexisting")}
    not_here = ({g["rule"] for g in foreign} | {g["rule"] for g, _w in stuck if not g.get("preexisting")}) - kept
    allow = [r for r in _allow_rules(h) + _project_allow_rules() if r not in not_here]
    if _all_covered(allow, call[0], call[1],
                    only=[e["rule"] for e in hit] + [g["rule"] for g in foreign] + [g["rule"] for g, _w in stuck]):
        return None
    if stuck:
        g, why = stuck[0]
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "ask",
            "permissionDecisionReason": "the gt grant for %s has ended, but gt could not take its rule %s out of "
            "settings.json (%s); this needs a new yes. Take the rule out by hand." % (g.get("pattern"), g["rule"], why)}}
    if foreign:
        g = foreign[0]
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "ask",
            "permissionDecisionReason": "the gt grant for %s was given for %s, not this one; this needs a yes "
            "here" % (g.get("pattern"), "another session" if g.get("project") in (None, ctx[1])
                      else "another project (%s)" % g.get("project"))}}
    e = hit[0]
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "ask",
        "permissionDecisionReason": "the gt grant for %s has %s; this needs a new yes"
        % (e.get("pattern"), _WHY_WORD.get(e.get("why"), "ended"))}}


def denied_guidance(payload, h=None):
    """PermissionDenied: the user's way out, in one message. -> text or None. The paste line carries the exact
    command shlex-quoted (0.23.0 review, H1: in double quotes, a backtick, $() or closing quote ran in the user's
    shell at paste time), and never a first-word wildcard, which would let every command of that name through."""
    call = _payload_call(payload)
    if not call:
        return None
    tool, ti = call
    cmd = (ti.get("command") or "").strip() if tool == "Bash" else ""
    # no paste line for a command `add` would read as a wildcard (a `*`: 0.23.0 review, N2), or too long to show
    shown = cmd if cmd and "\n" not in cmd and "\r" not in cmd and "*" not in cmd and len(cmd) <= 80 else ""
    low = None
    for lvl in ld.LEVELS[1:]:
        if _all_covered(ld.rules_for(lvl, h)["allow"], tool, ti):
            low = lvl
            break
    lines = ["Claude Code refused %s%s. Only you can lift that; Claude cannot and should not try "
             "another route." % (tool, (" `%s`" % shown) if shown else "")]
    if shown:
        q = shlex.quote(shown)
        lines += ["  one time or for a while (run in your terminal):",
                  "    python3 ~/.claude/golden-thread/hooks/gt_grant.py add %s once" % q,
                  "    python3 ~/.claude/golden-thread/hooks/gt_grant.py add %s 30m   (or 2h, or forever)" % q]
    elif tool == "Bash":
        lines.append("  this command cannot be shown as a one-line grant (it is long, spans lines, or holds a `*` "
                     "that a grant reads as a wildcard): grant the exact command with /gt:gt-grant")
    else:
        lines.append("  a grant for %s is a rule you write, e.g. %s(<path>), and it can only be forever: "
                     "/gt:gt-grant" % (tool, tool))
    if low:
        lines.append("  or for everything like it: python3 ~/.claude/golden-thread/hooks/"
                     "gt_settings.py set lockdown %s   (/gt:gt-settings lockdown)" % low)
    lines.append("  /gt:gt-grant explains each choice; /gt:gt-grant list shows what is live.")
    return "\n".join(lines)


# ------------------------------------------------------------------ CLI and hooks
def person_check(reason, has_terminal=None, scope=None):
    """-> None when the person is there, else the refusal text. On EVERY grant and on every lockdown change that
    loosens the level (gt_lockdown's CLI asks through here), unlock on or off: stdin and stderr terminals, then
    the code typed back on /dev/tty (POSIX; Windows has no /dev/tty), then gt unlock's fresh factor. No path
    decides to skip any of it (0.23.0 review, M1)."""
    tty = has_terminal or gt_tty.has_terminal
    if not (tty(sys.stdin) and tty(sys.stderr)):
        return ("refused: this is typed at your own terminal (stdin and stderr), not through a pipe or Claude's "
                "Bash tool; nothing changed.")
    if os.name != "nt":
        bad = typed_challenge(reason)
        if bad:
            return bad
    refused = _confirm(reason, scope)
    if refused is not None:
        return "refused: this needs a fresh confirmation from gt unlock (%s)%s; nothing changed." % (
            refused, _refusal_words(refused))
    return None


# What a refusal code means, in plain words, so a person is told why and not left to read a code. A code not
# listed here is shown as before.
_REFUSAL_WORDS = {
    "factor_cancelled": "the Touch ID prompt was dismissed",
    "factor_fallback_refused": "a password is not accepted for this approval: touch the sensor with an enrolled finger",
    "factor_timeout": "nobody touched the sensor in time",
    "factor_locked_out": "Touch ID is locked out: unlock the Mac with its password, then try again",
    "factor_wrong": "the fingerprint was not recognised",
    "factor_unavailable": "Touch ID is not available on this Mac",
}


def _refusal_words(code, platform=None):
    platform = sys.platform if platform is None else platform
    if platform == "darwin":
        words = _REFUSAL_WORDS
    elif platform == "win32":
        words = {
            "factor_unavailable": "Windows Hello is not available on this PC",
            "factor_cancelled": "the Windows Hello prompt was dismissed",
            "factor_timeout": "nobody answered the Windows Hello prompt in time",
            "factor_locked_out": "Windows Hello is locked out: sign in to Windows with your PIN or password, then try again",
            "factor_wrong": "Windows Hello did not recognise you",
            "factor_fallback_refused": "a password is not accepted for this approval: use Windows Hello",
        }
    else:
        words = {
            "factor_unavailable": "no fingerprint or face check is available on this machine",
            "factor_cancelled": "the approval prompt was dismissed",
            "factor_timeout": "nobody answered the approval prompt in time",
            "factor_locked_out": "the approval check is locked out: try again after signing in",
            "factor_wrong": "the approval check did not recognise you",
            "factor_fallback_refused": "a password is not accepted for this approval: use the approval check",
        }
    w = words.get(code)
    return (": " + w) if w else ""


def terminal_refusal(has_terminal=None):
    """-> the refusal text when no person is at a terminal, else None. No environment variable
    stands in for a person (phase 108): a test passes `has_terminal` or uses a pseudo-terminal."""
    if (has_terminal or gt_tty.has_terminal)(sys.stdin):
        return None
    return ("refused: a grant is yours to give, and there is no terminal here. Run this "
            "in your own terminal.")


def typed_challenge(reason):
    """-> None when the person at the terminal typed back the code shown there, else the refusal text.
    With gt unlock off, isatty() alone was the whole check and `script -q /dev/null ...` satisfied it
    (validation F2). The code is shown on, and read from, /dev/tty, so a bare wrapper that cannot read
    its own output fails. `add` asks it on every grant (POSIX), unlock on or off, after checking that
    stdin and stderr are terminals. LIMIT, stated in SECURITY.md: this is a speed
    bump, not proof of a person -- a program that drives a pseudo-terminal, reads the code and types it
    back passes; only gt unlock's enrolled factors prove a person."""
    import random
    code = "%04d" % random.SystemRandom().randrange(10000)
    try:
        fd = os.open("/dev/tty", os.O_RDWR | getattr(os, "O_BINARY", 0))
    except OSError:
        return "refused: a grant needs a terminal it can show a code on; run this in your own terminal."
    try:
        os.write(fd, ("\ngt grant: %s\nType %s to confirm (anything else cancels): " % (reason, code)).encode())
        buf = b""
        while b"\n" not in buf:
            chunk = os.read(fd, 64)
            if not chunk:
                break
            buf += chunk
    finally:
        os.close(fd)
    return None if buf.decode("utf-8", "replace").strip() == code else "refused: the code did not match; nothing changed."


CONFIRM_SCOPE = "gt:settings:security"
_UNLOCK_TEST_VARS = ("GT_UNLOCK_HOME", "GT_UNLOCK_TEST_SERVER_PID", "GT_UNLOCK_STDIN_ANSWERS")   # gt_anchor's


def _scrub_unlock_test_env():
    """Outside a throwaway test home, drop gt unlock's test switches (gt_anchor.scrub_unlock_test_env): they could
    point the confirmation at another authority or answer its prompt. If that rule cannot be loaded, drop them all."""
    try:
        import gt_anchor
        gt_anchor.scrub_unlock_test_env()
    except Exception:                                    # noqa: BLE001 - cannot tell: treat as a real home
        for n in _UNLOCK_TEST_VARS:
            os.environ.pop(n, None)


def _confirm(reason, scope=None):
    """-> None when gt unlock confirms (or is off), else a short refusal code. Always gt unlock's own client from
    beside this file, in this process, asked for a fresh confirmation (`request`) of gt:settings:security with
    `reason` naming the exact rule and duration. No environment variable names the program that confirms: the
    grant-unlock override variable is gone (0.23.0 review), because any process able to set it pointed it at `exit 0` and
    granted itself a permission rule. A client that cannot load, raises or answers anything but allowed refuses.
    LIMIT: the authority may count a step-up made in the last fresh_s seconds, or a relaxed session, as this one;
    `add` therefore also asks the typed code on every grant (POSIX)."""
    _scrub_unlock_test_env()
    try:
        import gt_unlock_client as cl
        res = cl.check(scope or CONFIRM_SCOPE, request=True, reason=reason,
                       answer=cl.tty_answer if gt_tty.has_terminal(sys.stdin) else None)
    except Exception as e:                               # noqa: BLE001 - unknown is a refusal
        return "error:%s" % type(e).__name__
    if isinstance(res, dict) and res.get("allowed") is True:
        return None
    return (res.get("code") if isinstance(res, dict) else None) or "refused"


def _read_payload():
    try:
        d = json.loads(sys.stdin.read() or "")
        return d if isinstance(d, dict) else None
    except ValueError:
        return None


def _no_grants():
    """True when there is certainly no grant on this machine (state absent, or without grants and without the
    tombstones of ended ones)."""
    try:
        p = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "lockdown",
                         "state.json")
        with open(p, encoding="utf-8") as fh:
            text = fh.read()
        return '"grants"' not in text and '"ended"' not in text
    except OSError:
        return True


def _hook(fn):
    """Run a hook body: any exception is silence (fail open)."""
    try:
        out = fn()
        if out:
            sys.stdout.write(json.dumps(out) + "\n")
    except Exception:                                    # noqa: BLE001
        pass
    return 0


def main(argv=None, has_terminal=None):
    a = list(sys.argv[1:] if argv is None else argv)
    if not a or a[0] in ("-h", "--help"):
        print(__doc__)
        return 0 if a else 2
    cmd, rest = a[0], [x for x in a[1:] if x != "--hook"]
    if cmd in ("gate", "spend") and _no_grants():
        return 0
    if cmd == "gate":
        return _hook(lambda: gate(_read_payload()))
    if cmd == "spend":
        return _hook(lambda: spend(_read_payload()) and None)
    if cmd == "denied":
        payload = _read_payload()
        try:
            release(payload)                             # a denied call gives back its reserved once
        except Exception:                                # noqa: BLE001 - fail open
            pass

        def _denied():
            msg = denied_guidance(payload)
            return {"systemMessage": msg,
                    "hookSpecificOutput": {"hookEventName": "PermissionDenied",
                                           "additionalContext": "The user was shown how to "
                                           "grant this. Ask them; do not look for a way round "
                                           "the refusal."}} if msg else None
        return _hook(_denied)
    if cmd == "sweep" and "--hook" in a:
        def _sw():
            rep = sweep()
            parts = (["gt grants: ended %d (expired or spent)" % len(rep["ended"])]
                     if rep["ended"] else []) + ["gt grants: " + m for m in rep.get("stuck") or []] \
                + list(rep.get("testing") or [])
            return {"systemMessage": "; ".join(parts)} if parts else None
        return _hook(_sw)
    try:
        if cmd == "add":
            if len(rest) != 2:
                print("usage: gt_grant.py add PATTERN once|<N>m|<N>h|forever", file=sys.stderr)
                return 2
            kind, _secs = parse_duration(rest[1])
            refusal = terminal_refusal(has_terminal)
            if refusal:
                print(refusal)
                return 1
            rule = pattern_to_rule(rest[0])
            check_kind(rule, kind)
            reason = "grant %s %s" % (rule, rest[1])
            bad = person_check(reason, has_terminal)
            if bad:
                print(bad)
                return 1
            import gt_action_token as AT
            # bound to where it was made (L6): the folder this ran in, and the Claude Code session when run from
            # one (`!` in the prompt sets CLAUDE_CODE_SESSION_ID); a forever grant ignores both
            g = add(rest[0], rest[1], token=AT.token_from_env(), project=os.getcwd(),
                    session=os.environ.get("CLAUDE_CODE_SESSION_ID") or None)
            print("granted %s: %s (%s)" % (g["id"], g["rule"],
                  "until %s" % time.strftime("%H:%M", time.localtime(g["expires_at"]))
                  if g["kind"] == "timed" else g["kind"]))
            print("settings.json backed up first. Claude Code applies the rule when it reloads "
                  "settings; restart it if it still asks.")
            return 0
        if cmd == "list":
            print(format_list(list_grants()))
            return 0
        if cmd == "revoke":
            if len(rest) != 1:
                print("usage: gt_grant.py revoke ID", file=sys.stderr)
                return 2
            try:
                g = revoke(rest[0])
            except ld.LockdownError as e:            # N6: say why, and name the rule to take out by hand
                rules = [x.get("rule") for k, x in ld.grants().items() if k.startswith(rest[0])]
                print("refused: %s\n  the grant's rule, to take out of settings.json by hand: %s"
                      % (e, ", ".join(r for r in rules if r) or "?"))
                return 1
            print("revoked %s: %s" % (g["id"], g["rule"]))
            return 0
        if cmd == "sweep":
            rep = sweep()
            print("ended %d grant(s)" % len(rep["ended"]))
            for m in rep.get("stuck") or []:
                print(m)
            for m in rep.get("testing") or []:
                print(m)
            return 0
    except KeyError:
        print("no such grant: %s (gt_grant.py list)" % rest[0], file=sys.stderr)
        return 1
    except ValueError as e:
        print("refused: %s" % e)
        return 1
    except ld.LockdownError as e:
        print("refused: %s" % e)
        return 1
    print("usage: gt_grant.py add|list|revoke|sweep|gate|spend|denied", file=sys.stderr)
    return 2


if __name__ == "__main__":
    # paranoid.signed_manifest (0.21.0): when gt's code is sealed, a hook checks its own files
    # first (gt_integrity_gate: one stat() when the group is off). Only as a hook -- the CLI
    # forms of this script stay usable, and are the repair route.
    try:
        import gt_integrity_gate as _gig
    except ImportError:
        _gig = None
    if _gig is not None:
        _gig.check(__file__, "guard" if sys.argv[1:2] == ["gate"] else "reporter", when="--hook" in sys.argv)
    sys.exit(main())
