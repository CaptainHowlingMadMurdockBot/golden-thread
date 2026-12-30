"""The one slash command table.

Data and pure functions only: standard library, no reads of the disk.

ROW = name: {"route": session|console|terminal|gone,
             "scope": conversation|machine|"",
             "act": console action id or "",
             "aliases": (...),
             "phone": session|page|mac}

canonical(text) -> text with an alias replaced by its command (/new -> /clear)
decide(text, surface, listed=None, refused=None)
    -> {"route", "name", "scope", "act", "why"}
"""

import re

ROUTES = ("session", "console", "terminal", "gone")
SURFACES = ("console", "phone")

TABLE = {}


def _add(names, route, scope="", act=None, phone=None, aliases=None):
    aliases = aliases or {}
    if phone is None:
        phone = {"session": "session", "console": "page",
                 "terminal": "mac", "gone": "page"}[route]
    for name in names.split():
        TABLE[name] = {
            "route": route,
            "scope": scope,
            "act": (name if act is None else act) if route == "console" else "",
            "aliases": tuple(aliases.get(name, ())),
            "phone": phone,
        }


# A. Runs in the console session.
_add(
    "clear compact context usage goal recap rename init insights "
    "security-review advisor autocompact auto-mode-setup fast heapdump import "
    "reload-skills skill-doctor list-agents team-onboarding usage-credits "
    "ultrareview big-bets "
    "model effort config "
    "mcp agents output-style",
    "session",
    aliases={
        "clear": ("reset", "new"),
        "usage": ("cost", "stats"),
        "config": ("settings",),
    },
)

# A. Bundled skills: listed, need the Full preset.
BUNDLED_SKILLS = (
    "batch claude-api claude-approvals code-review dataviz debug deep-research "
    "design-sync eval-builder fewer-permission-prompts loop plugin-authoring "
    "run run-skill-generator schedule simplify update-config verify "
    "workflow-authoring"
).split()
_add(
    " ".join(BUNDLED_SKILLS),
    "session",
    aliases={
        "code-review": ("review", "ship:review"),
        "loop": ("proactive",),
        "schedule": ("routines",),
    },
)

# A. Skills documented but not always listed: session when listed, else terminal.
UNLISTED_SKILLS = (
    "artifact-capabilities artifact-diagramming claude-in-chrome design motion "
    "ship slides steward whiteboard"
).split()
_add(
    " ".join(UNLISTED_SKILLS),
    "terminal",
    scope="conversation",
    aliases={"steward": ("ship:steward",)},
)

# B. Done by the console.
_add(
    "help keybindings theme resume export doctor memory permissions vim "
    "status exit copy skills tasks plan diff hooks btw stop workflows continue",
    "console",
    aliases={
        "doctor": ("checkup",),
        "permissions": ("allowed-tools",),
        "exit": ("quit",),
        "tasks": ("bashes",),
    },
)
_add("add-dir cd", "console", act="fixed-folder")
_add("restart reload-plugins", "console", act="restart",
     aliases={"restart": ("update",)})
_add("background", "console", act="no-window",
     aliases={"background": ("bg",)})
# /gc: the console's own command (lists the console's commands, hands over to a terminal). The page only.
_add("gc", "console", act="x-gc", phone="mac")

# C. Opens a terminal, about this conversation.
_add(
    "rewind branch fork subtask teleport remote-control autofix-pr desktop "
    "voice artifacts project tags",
    "terminal",
    scope="conversation",
    aliases={
        "rewind": ("checkpoint", "undo"),
        "teleport": ("tp",),
        "remote-control": ("rc",),
        "desktop": ("app",),
    },
)

# D. Opens a terminal, about this Mac or account.
_add(
    "login logout plugin sandbox statusline ide terminal-setup "
    "privacy-settings upgrade install-github-app install-slack-app "
    "setup-bedrock setup-vertex web-setup remote-env chrome access feedback "
    "bug changelog notifications rate-limit-options passes mobile radio "
    "powerup stickers buddy",
    "terminal",
    scope="machine",
    aliases={
        "bug": ("share",),
        "changelog": ("release-notes",),
        "mobile": ("ios", "android"),
    },
)

# E. About the terminal screen itself, or removed.
_add("color focus scroll-speed tui pr-comments ultraplan", "gone")

# Session commands that the console handles itself when given no value.
BARE = {"model": "model-picker", "effort": "effort-picker", "config": "settings"}

# H. Claude Code's internal names: left out of the picker.
HIDDEN = frozenset(("__remote-workflow", "workflow-launch-exec", "extra-usage"))

ALIASES = {}
for _name, _row in TABLE.items():
    for _alias in _row["aliases"]:
        ALIASES[_alias] = _name
del _name, _row

_SCREEN = ("/%s is about the terminal screen itself. "
           "Use the Appearance menu here.")
WHY = {
    "add-dir": "A console session's folder is fixed. Start a new session there.",
    "cd": "A console session's folder is fixed. Start a new session there.",
    "background": "A console session already runs without a window.",
    "stop": "A console session already runs without a window. "
            "/stop stops it, asking first.",
    "workflows": "This is the console's own Workflows page. For Claude Code's, "
                 "use /gc terminal /workflows.",
    "continue": "This is the console's own page. For Claude Code's, "
                "use /gc terminal /continue.",
    "gc": "The console's own command: /gc lists what only the console has; "
          "/gc terminal carries this session on in a terminal.",
    "restart": "The console restarts the session.",
    "reload-plugins": "The console restarts the session, which reloads plugins.",
    "color": _SCREEN % "color",
    "focus": _SCREEN % "focus",
    "scroll-speed": _SCREEN % "scroll-speed",
    "tui": _SCREEN % "tui",
    "pr-comments": "Claude Code removed /pr-comments. "
                   "Ask Claude to read the pull request's comments instead.",
    "ultraplan": "Claude Code removed /ultraplan. Use /plan instead.",
}

_SLASH = re.compile(r"^\s*/([A-Za-z0-9_][A-Za-z0-9_:.\-]*)(?:\s+(.*?))?\s*$",
                    re.S)
_GT = re.compile(r"^gt[A-Za-z0-9_.\-]*:.+")


def split(text):
    """'/name args' -> (name, args). (None, '') when it is not a /word."""
    m = _SLASH.match(text if isinstance(text, str) else "")
    if not m:
        return None, ""
    return m.group(1).lower(), (m.group(2) or "").strip()


def canonical(text):
    """Text with an alias replaced by its command: '/new x' -> '/clear x'."""
    if not isinstance(text, str):
        return text
    m = _SLASH.match(text)
    if not m:
        bare = text.strip().lower()
        return ALIASES.get(bare, text)
    name = m.group(1).lower()
    if name not in ALIASES:
        return text
    start, end = m.span(1)
    return text[:start] + ALIASES[name] + text[end:]


def _names(values):
    if not values:
        return set()
    if isinstance(values, str):
        values = values.split()
    out = set()
    for v in values:
        if isinstance(v, str) and v.strip():
            out.add(v.strip().lstrip("/").lower())
    return out


def _out(route, name, scope, act, why):
    return {"route": route, "name": name, "scope": scope, "act": act,
            "why": why}


def _terminal_why(name, scope):
    if scope == "machine":
        return "/%s is about this Mac or account. It opens a terminal." % name
    return "/%s needs Claude Code's own screen. It opens a terminal." % name


def decide(text, surface="console", listed=None, refused=None):
    """Where a typed line goes. First match wins; see the module docstring."""
    typed, args = split(text)
    if typed is None:
        return _out("message", "", "", "", "Not a slash command.")

    name = ALIASES.get(typed, typed)
    row = TABLE.get(name)
    both = {typed, name}
    listed_set = _names(listed)
    refused_set = _names(refused)

    # A gt command is always the session's.
    if _GT.match(typed):
        return _out("session", typed, "", "",
                    "A gt command. It runs in a Full session.")

    # 1. The console does it: free, and works before a session starts.
    if row is not None:
        here = surface != "phone" or row["phone"] == "page"
        if row["route"] == "console" and row["act"] and here:
            return _out("console", name, row["scope"], row["act"],
                        WHY.get(name, "The console does /%s itself." % name))
        if name in BARE and not args and (surface != "phone" or here
                                          or row["phone"] == "session"):
            return _out("console", name, row["scope"], BARE[name],
                        "With no value, the console opens its own page "
                        "for /%s." % name)

    # 2. The live session refuses it: terminal.
    if both & refused_set:
        scope = row["scope"] if row is not None else ""
        return _out("terminal", name, scope, "", _terminal_why(name, scope))

    # 3. The live session lists it: session.
    if both & listed_set:
        return _out("session", name, "", "",
                    "The session lists /%s." % name)

    # 4. The table row: the fallback before a session starts.
    if row is not None:
        route, scope = row["route"], row["scope"]
        if route == "console":
            # Only reached on a phone, for a row the page cannot do.
            return _out("terminal", name, "machine", "",
                        "/%s needs the Mac." % name)
        if route == "terminal":
            return _out(route, name, scope, "", _terminal_why(name, scope))
        if route == "gone":
            return _out(route, name, scope, "",
                        WHY.get(name, "Claude Code no longer has /%s." % name))
        return _out(route, name, scope, "",
                    WHY.get(name, "/%s runs in the session." % name))

    # 5. Any other /word: not sent.
    return _out("unknown", typed, "", "",
                "Claude Code has no /%s in this session" % typed)
