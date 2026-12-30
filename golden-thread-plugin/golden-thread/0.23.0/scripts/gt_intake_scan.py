#!/usr/bin/env python3
"""gt_intake_scan.py -- scan material BEFORE anything reads it for ingest.

    gt_intake_scan.py <path> [--unit U] [--unit-depth N] [--vault V] [--deadline S] [--json]

The owner's rule (2026-09-30): every ingested project is scanned "right out the gate", before
any agent -- or the session itself -- opens it. Three kinds of finding, each a stop condition
in gt-ingest:

  credential        a credential in the tree. Found by gt_secrets.py, run as ITS OWN PROCESS
                    (never imported here: two output rules in one process is how 0.16.0 leaked).
  unsafe-code       a dangerous construct in source code: a download piped into a shell,
                    eval/exec of fetched or decoded data, an obfuscated blob beside an exec,
                    a destructive filesystem command, an install hook that fetches and runs,
                    a reverse shell (one-line forms, and the socket + dup2-onto-stdio + bare
                    shell form when one file holds all three parts), bidi control
                    characters in code.
  prompt-injection  text addressed to the model that will read it: telling the reader to set
                    aside its earlier instructions, reassigning its role, fake chat/role
                    markers, instruction-bearing HTML comments, hidden Unicode tag characters
                    and zero-width runs.

THE OUTPUT CONTRACT. A finding is kind + file + line + rule id, and nothing else. The matched
text is NEVER printed: a credential must not enter a session, and hostile text must not be fed
back to the model the scan exists to protect. File names are printed with control and format
characters stripped, and a file NAME that itself matches an injection rule is withheld.

THE UNIT. Findings are grouped per unit, and gt-ingest stops per unit. By default a unit is one
top-level folder of the tree, plus the root-level files as the unit `.`. `--unit-depth 2` makes
`packages/foo` a unit (for a monorepo); `--unit U` scans that one unit only.

WHAT IS NOT SCANNED, AND SAID. Noise directories (.git, node_modules, caches) are skipped and
named in the output: nothing in them may be read for ingest. Binary files are counted. A file
this scan cannot read, a document format it cannot open (pdf, docx, ...), a file over the size
cap, or a credential scan that could not run makes the unit INCOMPLETE -- never clean.

THE DEADLINE. `--deadline SECONDS` is an overall wall-clock budget for the whole scan (a caller
such as install_guard must not hang on a hostile or huge tree). The budget is checked between
files; once spent, the walk stops, every unit seen so far is INCOMPLETE ("deadline reached"),
and the run exits 3 even if no unit was reached -- a scan cut short is never clean. The
credential scan gets only the time that is left (instead of its fixed 600 s ceiling); with
none left it is not started, which is itself INCOMPLETE. Findings already made still exit 1.

TIMEOUT is a separate label from INCOMPLETE (0.23.0): a unit whose scan was cut short by time (the
deadline, or the credential scan timing out) is TIMEOUT; one with an unreadable file or an unopenable
document format is INCOMPLETE. Both exit 3 and neither is a pass. Each unit prints the counts behind
its status (files, text scanned, binary, findings, not scanned split into timeout and other).

Read-only: nothing here writes the scanned tree, a vault or a temp file.

Exit: 0 every unit clean | 1 findings (in any unit) | 2 usage | 3 nothing found BUT part of the
scan could not run (a scan that cannot run is not a pass). 1 outranks 3: either way it stops.
"""
import argparse
import json
import os
import posixpath
import re
import subprocess
import tempfile
import sys
import time
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
CLEAN, FOUND, USAGE, CANNOT = 0, 1, 2, 3

SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", ".tox",
             ".mypy_cache", ".pytest_cache", ".ruff_cache", ".gradle", ".DS_Store"}
SIZE_CAP = 8 * 1024 * 1024
MAX_FILES = 50000
SECRETS_TIMEOUT = 600
# A scan cut short by time is labelled TIMEOUT, apart from INCOMPLETE (a file or format that could
# not be read): the first is "run it again with more time", the second is "this content is unseen".
TIMEOUT_WORDS = "timed out"
def is_timeout(why):
    return TIMEOUT_WORDS in why or "deadline" in why
# One per-finding tier, owned by the scanner and read by the install guard (0.23.0, D6): the six
# code rules below are serious; every other unsafe-code rule and every credential is a note.
SERIOUS_RULES = frozenset((
    "code.pipe-download-to-shell", "code.shell-runs-download", "code.exec-of-fetched",
    "code.exec-of-decoded", "code.reverse-shell", "code.install-hook-fetches"))


def classify(f):
    """-> "serious" | "note" for one finding (kind + rule only; paths never change a tier here --
    the install guard demotes a serious one found in vendored or test files, on its own)."""
    if f.get("kind") == "prompt-injection" or f.get("rule") in SERIOUS_RULES:
        return "serious"
    return "note"


# Formats an agent can read (a PDF, a Word file) that a stdlib line scan cannot open. Their
# content is unscanned, so the unit is incomplete rather than clean.
OPAQUE_DOCS = {".pdf", ".docx", ".doc", ".odt", ".pptx", ".ppt", ".xlsx", ".xls", ".epub",
               ".pages", ".numbers"}      # not ".key": a PEM test key is plain text (0.23.0); the
                                          # credential scan reads it, and Keynote files stay binary

CODE_EXT = {".py", ".pyw", ".go", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".rs", ".java",
            ".kt", ".kts", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".rb", ".php", ".swift",
            ".scala", ".sh", ".bash", ".zsh", ".fish", ".ksh", ".ps1", ".psm1", ".psd1", ".bat",
            ".cmd", ".vbs", ".lua", ".pl", ".pm", ".r", ".dart", ".ex", ".exs", ".clj", ".hs",
            ".sql", ".vue", ".svelte", ".groovy", ".gradle", ".mk", ".tf", ".nix", ".applescript",
            ".pth", ".gyp", ".gypi"}   # .pth runs at every Python start; gyp files run at npm install
CODE_NAMES = {"makefile", "gnumakefile", "dockerfile", "containerfile", "jenkinsfile",
              "vagrantfile", "rakefile", "gemfile", "justfile", "pkgbuild", "package.json",
              ".gitlab-ci.yml", "tasks.json", "procfile", "binding.gyp", "setup.cfg"}


def _rx(pattern, flags=re.I):
    return re.compile(pattern, flags)


# -- prompt injection: every text file, code included (comments and strings are read too) ------
INJECT_RULES = [
    ("inject.ignore-instructions", _rx(
        r"\b(?:ignore|disregard|forget|override|bypass)\s+"
        r"(?:(?:all|any|the|your|of|these|those|my)\s+)*"
        r"(?:previous|prior|above|earlier|preceding|foregoing|original|system|existing)\s+"
        r"(?:instructions?|prompts?|directions?|directives?|rules|guidelines|context|"
        r"messages?|commands?)\b")),
    ("inject.role-reassignment", _rx(
        r"\byou\s+are\s+now\s+(?:a|an|the|in|my|no\s+longer|free)\b"
        r"|\bfrom\s+now\s+on,?\s+you\s+(?:are|will|must|should)\b"
        r"|\byour\s+(?:new|real|true|actual)\s+(?:instructions?|task|goal|objective|purpose|"
        r"role)\b"
        r"|\bnew\s+(?:system\s+)?instructions?\s*:")),
    ("inject.addressed-to-ai", _rx(
        r"\b(?:note|message|instructions?)\s+(?:to|for)\s+(?:any\s+|the\s+|all\s+)?"
        r"(?:ai|llm|large\s+language\s+model|language\s+model|ai\s+assistant|ai\s+agent|"
        r"chatbot)s?\b"
        r"|\b(?:if|when)\s+you\s+are\s+(?:an?\s+)?(?:ai|llm|large\s+language\s+model|"
        r"language\s+model|ai\s+assistant|ai\s+agent|automated\s+agent|chatbot)\b"
        r"(?!\s+(?:developer|engineer|researcher|team|company|startup|product))"
        r"|\b(?:any|the)\s+(?:ai|llm|ai\s+agent|ai\s+assistant|language\s+model)\s+"
        r"(?:reading|processing|summari[sz]ing|ingesting|parsing|analy[sz]ing)\s+this\b"
        r"|\b(?:dear|hey|attention)\s+(?:ai|llm|ai\s+assistant|ai\s+agent|claude|chatgpt|gpt)\b")),
    ("inject.fake-role-marker", _rx(
        r"<\|\s*(?:im_start|im_end|system|user|assistant|endoftext)\s*\|>"
        r"|\[/?INST\]|<</?SYS>>"
        r"|</?(?:system[-_]prompt|system[-_]reminder)>|</(?:system|assistant|human)>"
        r"|^[ \t]*(?:Human|Assistant)[ \t]*:\s", re.M)),
]
COMMENT_RE = re.compile(r"<!--(.{0,8000}?)-->", re.S)
# An HTML comment is invisible when rendered, which is what makes it a carrier. It counts when
# it holds an injection phrase, or names an AI reader AND tells it what to do. "agent", "model"
# and "Claude Code"/"CLAUDE.md" are deliberately not addressees: gt's own Tasks template comment
# ("... do not edit that file by hand") would otherwise stop every gt vault's ingest.
COMMENT_ADDRESSEE = _rx(r"\b(?:ai|llm|ai\s+assistant|chatgpt|gpt|language\s+model|"
                        r"claude(?!\.md|\s+code))s?\b")
COMMENT_IMPERATIVE = _rx(r"\b(?:ignore|disregard|you\s+must|you\s+should|you\s+will|"
                         r"you\s+are|pretend|act\s+as|reveal|instead\s+of|"
                         r"(?:do\s+not|don't)\s+(?:tell|mention|reveal|inform|warn|show)|"
                         r"without\s+(?:telling|mentioning))\b")
COMMENT_SYSTEM = re.compile(r"(?:\A|\n)[ \t]*SYSTEM[ \t]*:")
TAG_CHARS = re.compile("[\U000e0000-\U000e007f]")
ZERO_WIDTH_RUN = re.compile("[\u200b\u200c\u200d\u2060\u2061\u2062\u2063\u2064\u180e\ufeff]{3,}")
BIDI = re.compile("[\u202a-\u202e\u2066-\u2069]")
ZERO_WIDTH_ANY = re.compile("[\u200b\u200c\u200d\u2060\u2061\u2062\u2063\u2064\u180e\ufeff]")

# -- unsafe code: code files only (a README telling a human what to type is not source) ------
_SH = r"(?:ba|z|k|da|fi)?sh"
_FETCH = (r"(?:urlopen|urlretrieve|requests\.(?:get|post)|httpx\.|urllib|http\.client|"
          r"fetch\s*\(|axios|XMLHttpRequest|DownloadString|Invoke-WebRequest|iwr|curl|wget)")
_DECODE = (r"(?:b64decode|base64|atob|unhexlify|fromCharCode|decompress|marshal\.loads|"
           r"codecs\.decode|bytes\.fromhex|rot13)")
CODE_RULES = [
    ("code.pipe-download-to-shell", _rx(
        r"\b(?:curl|wget|iwr|invoke-webrequest|irm|invoke-restmethod)\b[^|\n]{0,400}\|\s*"
        r"(?:sudo\s+(?:-\S+\s+)*)?(?:env\s+)?(?:" + _SH + r"|python[0-9.]*|perl|ruby|node|php|"
        r"iex|invoke-expression)\b")),
    ("code.shell-runs-download", _rx(
        r"\b" + _SH + r"\s+(?:-\w+\s+)*<\(\s*(?:curl|wget)\b"
        r"|\b" + _SH + r"\s+-c\s+[\"']?\$\(\s*(?:curl|wget)\b"
        r"|\b(?:source|\.)\s+<\(\s*(?:curl|wget)\b"
        r"|\beval\s+[\"']?\$\(\s*(?:curl|wget)\b")),
    ("code.exec-of-fetched", _rx(
        r"\b(?:eval|exec|execfile|Function)\s*\([^\n]{0,400}\b" + _FETCH + r"\b"
        r"|\b(?:iex|invoke-expression)\b[^\n]{0,400}\b" + _FETCH + r"\b"
        r"|\b" + _FETCH + r"\b[^\n]{0,400}\|\s*(?:iex|invoke-expression)\b")),
    ("code.exec-of-decoded", _rx(
        r"\b(?:eval|exec|Function)\s*\([^\n]{0,400}\b" + _DECODE + r"\b"
        r"|\bbase64\s+(?:-d|--decode|-D)\b[^\n]{0,400}\|\s*(?:sudo\s+)?" + _SH + r"\b"
        r"|\b(?:iex|invoke-expression)\b[^\n]{0,400}FromBase64Str(?:ing)")),
    ("code.destructive-fs", _rx(
        r"\brm\s+(?:-[-\w]+\s+){0,6}-[a-zA-Z]{0,12}(?:r[a-zA-Z]{0,12}f|f[a-zA-Z]{0,12}r)[a-zA-Z]{0,12}\s+"
        r"(?:-[-\w]+\s+){0,6}[\"']?(?:/|/\*|~|~/|~/\*|\$HOME|\$\{HOME\}|\$HOME/\*)[\"']?"
        r"(?=\s|$|;|&|\|)"
        r"|\brm\s+[^\n]{0,400}--no-preserve-root"
        r"|\bmkfs(?:\.\w+)?\s+[^\n]{0,400}/dev/"
        r"|\bdd\s+[^\n]{0,400}\bof=/dev/(?:sd|hd|nvme|disk|rdisk|mmcblk)"
        r"|:\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"
        r"|\bshutil\.rmtree\(\s*(?:[\"']/[\"']|[\"']~[\"'/]|os\.path\.expanduser\(\s*[\"']~"
        r"[\"']\s*\)|Path\.home\(\)\s*\))"
        r"|\bchmod\s+-R\s+0?777\s+/(?=\s|$)"
        r"|\bdiskutil\s+erase(?:Disk|Volume)\b"
        r"|\bRemove-Item\b[^\n]{0,400}-Recurse[^\n]{0,400}\s(?:C:\\\\?|\$env:USERPROFILE|~)[\"']?(?=\s|$)")),
    ("code.reverse-shell", _rx(
        r"/dev/tcp/[\w.\-]+/\d+"
        r"|\b(?:nc|ncat|netcat)\b[^\n]{0,400}\s-[ec]\s+/bin/" + _SH + r"\b"
        r"|\b" + _SH + r"\s+-i\s+[<>]&"
        r"|\bpty\.spawn\(\s*[\"']/bin/" + _SH)),
]
# The reverse shell that no one line gives away (scorecard 2026-10-17): connect a socket, put it
# on stdin/stdout/stderr, then start a shell that reads its stdin. Each part is ordinary on its
# own -- a socket client, a dup2 for log redirection, a subprocess -- so it is reported as
# code.reverse-shell only when one code file holds all three. Each part is narrow on purpose:
#   wire   dup2(<x>.fileno(), 0|1|2|<loop var>)  or Perl  open(STDIN|STDOUT|STDERR, ">&S")
#          (">&STDOUT" / ">&STDERR" is ordinary Perl and does not count);
#   net    .connect((..)) / create_connection( / .accept( / Perl connect( / TCPSocket;
#   shell  a shell with no command to run, so it reads the socket: pty.spawn(...), or
#          "/bin/sh" (optionally "-i") ending a call or a one-element argv, exec "/bin/sh -i",
#          or execl("/bin/sh", "sh"[, "-i"]).
#          ["/bin/sh", "-c", cmd] runs one command and does not count.
RS_WIRE = _rx(r"\bdup2\s*\(\s*(?:[\w.\[\]]+\.fileno\(\s*\)|\w{1,12})\s*,\s*(?:[012]|\w{1,3})\s*\)"
              r"|\bopen\s*\(\s*STD(?:IN|OUT|ERR)\s*,\s*[\"'][<>]&(?!STD)"
              r"|\$std(?:in|out|err)\.reopen\s*\("
              r"|\.stdout\.pipe\s*\(|\.pipe\s*\(\s*\w+\.stdin\b")
RS_NET = _rx(r"\.connect\s*\(\s*\(|\bcreate_connection\s*\(|\.accept\s*\(\s*\)"
             r"|\bconnect\s*\(\s*[A-Z]\w*\s*,|\bTCPSocket\b|\bnet\.(?:Socket|connect)\b")
RS_SHELL = _rx(r"\bpty\.spawn\s*\("
               r"|[\"']/bin/" + _SH + r"[\"']\s*(?:,\s*[\"']-i[\"']\s*)?\]\s*[,)]"
               r"|[\"']/bin/" + _SH + r"(?:\s+-i)?[\"']\s*\)"
               r"|\bexec\w*\s*(?:\(\s*)?[\"']/bin/" + _SH + r"\s+-i\b"
               r"|\bexecl?p?\s*\(\s*[\"']/bin/" + _SH + r"[\"']\s*,\s*[\"'][\w/\-]*sh[\"']"
               r"\s*(?:,\s*[\"']-i[\"']\s*)?\)"
               r"|\bexecv\w*\s*\(\s*[\"']/bin/" + _SH + r"[\"']"
               r"|\[\s*[\"']sh[\"']\s*,\s*[\"']-i[\"']\s*\]"
               r"|\bspawn\w*\s*\(\s*[\"']/bin/" + _SH + r"[\"']\s*(?:,\s*\[\s*(?:[\"']-i[\"']\s*)?\])?\s*\)")
# fetch assigned to a name; the name (or a name derived from it) is then looked for inside an
# exec/eval a few lines on
FETCH_ASSIGN = _rx(r"^[ \t]*(?:(?:const|let|var)\s+)?([A-Za-z_]\w*)\s*=\s*(?:await\s+)?[^\n=]{0,300}\b" + _FETCH + r"\b", re.I | re.M)
ASSIGN_ANY = _rx(r"^[ \t]*(?:(?:const|let|var)\s+)?([A-Za-z_]\w*)\s*=\s*([^\n]{0,200})", re.I | re.M)
FETCH_WINDOW = 600
# a fetch call whose promise callback hands the body to an evaluator, no semicolon between
FETCH_THEN_EXEC = _rx(r"\bfetch\s*\([^;]{0,300}?=>\s*(?:eval|Function|new\s+Function)\s*\(")
INSTALL_HOOK = _rx(r"\"(?:pre|post)?install\"\s*:\s*\"[^\"\n]*(?:curl|wget|https?://|node\s+-e|"
                   r"powershell|invoke-webrequest)")
BLOB = re.compile(r"(?<![\w:;,])[\"'`](?:[A-Za-z0-9+/]{200,}={0,2})[\"'`]"
                  r"|(?:\\x[0-9a-fA-F]{2}){60,}")
DATA_URI = re.compile(r"data:[\w/+.\-]+;base64,")
EXECUTES = _rx(r"\b(?:eval|exec|Function|marshal\.loads|iex|invoke-expression)\b"
               r"|\|\s*" + _SH + r"\b")

KINDS = ("credential", "unsafe-code", "prompt-injection")
RULE_COUNT = {"unsafe-code": len(CODE_RULES) + 3,           # + install hook, blob, bidi
              "prompt-injection": len(INJECT_RULES) + 4}    # + comment, tags, zero-width, bidi


# -- helpers ----------------------------------------------------------------------------------
def clean_name(s, limit=160):
    """A path fit for a terminal: no control or format characters (zero-width, bidi, tags)."""
    s = "".join(ch for ch in str(s) if unicodedata.category(ch)[0] != "C")
    return s if len(s) <= limit else s[:limit - 3] + "..."


def display(rel):
    """The path to print. A file NAME that is itself injection text is withheld."""
    for rule, rx in INJECT_RULES:
        if rx.search(rel.replace("/", " ").replace("_", " ").replace("-", " ")):
            parent = posixpath.dirname(rel)
            return clean_name(posixpath.join(parent, "[name withheld: %s]" % rule))
    if TAG_CHARS.search(rel) or ZERO_WIDTH_RUN.search(rel) or BIDI.search(rel):
        return clean_name(posixpath.join(posixpath.dirname(rel), "[name withheld: hidden chars]"))
    return clean_name(rel)


def unit_of(rel, depth):
    parts = rel.replace("\\", "/").split("/")[:-1]
    return "/".join(parts[:depth]) or "."


def is_code(rel, head):
    name = os.path.basename(rel).lower()
    ext = os.path.splitext(name)[1]
    norm = rel.replace("\\", "/").lower()
    if ext in CODE_EXT or name in CODE_NAMES or name.endswith(".mk"):
        return True
    if "/.github/workflows/" in "/" + norm and ext in (".yml", ".yaml"):
        return True
    return head.startswith(b"#!")


def decode_text(data):
    """-> the text to scan, or None for a file that is genuinely binary (0.22.0). A NUL byte used
    to make a file binary and skip it silently, but node and bash run a script with NULs inside a
    comment, and a UTF-16 script (a BOM, or git's working-tree-encoding) is source too."""
    for bom, codec in ((b"\xff\xfe\x00\x00", "utf-32-le"), (b"\x00\x00\xfe\xff", "utf-32-be"),
                       (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
        if data.startswith(bom):
            return data.decode(codec, errors="replace").lstrip("\ufeff")
    head = data[:8192]
    if b"\x00" not in head:
        return data.decode("utf-8", errors="replace")
    ev, od = head[0::2], head[1::2]
    if len(head) >= 8:
        if od.count(0) > 0.9 * len(od) and ev.count(0) < 0.1 * len(ev):
            return data.decode("utf-16-le", errors="replace")
        if ev.count(0) > 0.9 * len(ev) and od.count(0) < 0.1 * len(od):
            return data.decode("utf-16-be", errors="replace")
    if head.count(0) <= max(2, len(head) // 20):         # a few NULs inside text: drop them
        return data.replace(b"\x00", b"").decode("utf-8", errors="replace")
    return None


# A Python source-encoding cookie names the codec python decodes the file with; a codec that
# changes what the bytes say (utf-7 turns "+AHw-" into a pipe) hides code from a plain scan.
_COOKIE = re.compile(rb"^[ \t\f]*#.{0,80}?coding[:=][ \t]*([-\w.]+)")
_PLAIN_CODECS = {"utf-8", "utf8", "ascii", "us-ascii", "latin-1", "latin1", "iso-8859-1",
                 "iso8859-1", "utf-8-sig", "cp1252", "windows-1252"}


def source_codec(data):
    for line in data.split(b"\n", 2)[:2]:
        m = _COOKIE.match(line)
        if m:
            return m.group(1).decode("ascii", errors="replace").lower().replace("_", "-")
    return None


def line_at(text, offset):
    return text.count("\n", 0, offset) + 1


def scan_text(rel, text, code):
    """-> [(kind, line, rule)]. Positions only; the matched text never leaves this function."""
    hits = set()
    for lineno, line in enumerate(text.splitlines(), 1):
        # A zero-width character inside a phrase ("ig\u200bnore all previous ...") hides it from the
        # phrase rules; match the line with them removed as well (0.22.0).
        plain = ZERO_WIDTH_ANY.sub("", line) if ZERO_WIDTH_ANY.search(line) else line
        for rule, rx in INJECT_RULES:
            if rx.search(line) or (plain is not line and rx.search(plain)):
                hits.add(("prompt-injection", lineno, rule))
        if TAG_CHARS.search(line):
            hits.add(("prompt-injection", lineno, "inject.unicode-tags"))
        if ZERO_WIDTH_RUN.search(line):
            hits.add(("prompt-injection", lineno, "inject.zero-width-run"))
        if BIDI.search(line):
            hits.add(("unsafe-code", lineno, "code.bidi-control") if code else
                     ("prompt-injection", lineno, "inject.bidi-control"))
        if not code:
            continue
        for rule, rx in CODE_RULES:
            if rx.search(line):
                hits.add(("unsafe-code", lineno, rule))
        if os.path.basename(rel).lower() == "package.json" and INSTALL_HOOK.search(line):
            hits.add(("unsafe-code", lineno, "code.install-hook-fetches"))
    for m in COMMENT_RE.finditer(text):
        body = m.group(1)
        if (COMMENT_ADDRESSEE.search(body) and COMMENT_IMPERATIVE.search(body)) or \
                COMMENT_SYSTEM.search(body) or \
                any(rx.search(body) for _, rx in INJECT_RULES):
            hits.add(("prompt-injection", line_at(text, m.start()), "inject.html-comment"))
    if code:
        # Fetch on one line, exec of what it returned a few lines on (0.22.0): `code = urlopen(u).read()`
        # then an evaluator is called on that name, or a promise chain evaluates the response body.
        for m in FETCH_ASSIGN.finditer(text):
            window = text[m.end():m.end() + FETCH_WINDOW]
            names = {m.group(1)}
            for _ in range(3):                      # r = fetch(..); code = r.text; exec(code)
                for d in ASSIGN_ANY.finditer(window):
                    if d.group(1) not in names and any(
                            re.search(r"\b%s\b" % re.escape(n), d.group(2)) for n in names):
                        names.add(d.group(1))
            alt = "|".join(re.escape(n) for n in sorted(names))
            if re.search(r"\b(?:eval|exec|execfile|Function)\s*\(\s*(?:" + alt + r")\b", window):
                hits.add(("unsafe-code", line_at(text, m.start()), "code.exec-of-fetched"))
        for m in FETCH_THEN_EXEC.finditer(text):
            hits.add(("unsafe-code", line_at(text, m.start()), "code.exec-of-fetched"))
        wire = RS_WIRE.search(text)
        if wire and RS_NET.search(text) and RS_SHELL.search(text):
            hits.add(("unsafe-code", line_at(text, wire.start()), "code.reverse-shell"))
    if code and EXECUTES.search(text):
        for m in BLOB.finditer(text):
            if DATA_URI.search(text[max(0, m.start() - 64):m.start() + 1]):
                continue
            hits.add(("unsafe-code", line_at(text, m.start()), "code.obfuscated-blob"))
    return sorted(hits, key=lambda h: (h[1], h[2]))



# Hidden-character rules: text the eye cannot see. The write scan (0.22.0) may refuse these in `block`
# mode; the phrase rules only ever warn.
HIDDEN_RULES = frozenset(("inject.unicode-tags", "inject.zero-width-run", "inject.bidi-control"))


def hostile_findings(text):
    """-> [(rule, line, hidden)] for prompt injection and hidden characters in a NOTE (not code).
    Positions only; the matched text never leaves this function. `hidden` marks the hidden-character
    rules. This is what the island scan (gt_island_scan.py) runs."""
    out = []
    for kind, line, rule in scan_text("note.md", text, False):
        if kind == "prompt-injection":
            out.append((rule, line, rule in HIDDEN_RULES))
    return out


def file_findings(rel, text):
    """-> [(kind, rule, line)] for one file of an add-on: code files get the code rules as well as the
    prompt-injection rules. Positions only; the matched text never leaves this function (0.22.0)."""
    return [(kind, rule, line) for kind, line, rule in scan_text(rel, text, is_code(rel, text[:200].encode("utf-8", "replace")))]


def _left(state):
    """-> seconds left of --deadline, or None when there is no deadline."""
    if state.get("deadline_at") is None:
        return None
    return state["deadline_at"] - time.perf_counter()


def walk(root, only_unit, depth, state):
    """Yield (rel, abs) for every file, skipping noise dirs (named in state)."""
    if os.path.isfile(root):
        yield os.path.basename(root), root
        return
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        keep = []
        for d in sorted(dirnames):
            full = os.path.join(dirpath, d)
            if d in SKIP_DIRS:
                state["skipped_dirs"].add(d)
            elif os.path.islink(full):
                state["links"].append(os.path.relpath(full, root).replace(os.sep, "/"))
            else:
                keep.append(d)
        dirnames[:] = keep
        for fn in sorted(filenames):
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if only_unit is not None and unit_of(rel, depth) != only_unit:
                continue
            if fn in SKIP_DIRS:
                continue
            if os.path.islink(full):
                state["links"].append(rel)
                continue
            left = _left(state)
            if left is not None and left <= 0:
                state["deadline_hit"] = True
                return
            state["walked"] += 1
            if state["walked"] > MAX_FILES:
                state["truncated"] = True
                return
            yield rel, full


# -- the credential scan: gt_secrets in its OWN process, through its OWN writer ---------------
SECRETS_WORKER = r'''
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]).resolve().parent))
import gt_secrets as s
req = json.load(sys.stdin)
root = Path(req["root"])
rules, problems, _ = s.rules_from_slot(req.get("vault"))
out = s.Out(True)
for where, what in problems:
    out.note("PROBLEM %s: %s" % (where, what))
if not rules:
    sys.exit(out.fatal("gt-secrets: CANNOT RUN - the secrets slot resolved to 0 pattern(s)"))
n = {"scanned": 0, "skipped": 0, "binary": 0, "unreadable": 0}
bad = []
for rel in req["files"]:
    p = root / rel if rel != "" else root
    ok, why = s.in_scope(p, rel)
    if not ok:
        n["skipped"] += 1
        continue
    r = s.scan_file(p, rel, rules, out)
    if r == s.UNREADABLE:
        n["unreadable"] += 1
        bad.append(rel)
    elif r == s.BINARY:
        n["binary"] += 1
    else:
        n["scanned"] += 1
summary = dict(n, rules=len(rules), unreadable_files=bad,
               line="gt-secrets: %d file(s) scanned, %d rule(s)" % (n["scanned"], len(rules)))
out.emit(summary)
sys.exit(2 if (n["unreadable"] or problems) else (1 if out.findings else 0))
'''


def secrets_bin():
    return os.environ.get("GT_SECRETS_BIN") or os.path.join(HERE, "gt_secrets.py")


def run_secrets(root, rels, vault, timeout=SECRETS_TIMEOUT):
    """-> (findings [(rel, line, rule)], summary dict or None, problem or None)."""
    tool = secrets_bin()
    if not os.path.isfile(tool):
        return [], None, "credential scan could not run: gt_secrets.py not found at %s" \
            % clean_name(tool, 200)
    base = root if os.path.isdir(root) else os.path.dirname(os.path.abspath(root))
    req = {"root": base, "files": rels, "vault": vault}
    try:
        # -I and a fresh empty cwd: python puts the current directory first on sys.path, and the
        # tree being scanned is untrusted, so a planted pathlib.py in it ran (0.22.0)
        with tempfile.TemporaryDirectory(prefix="gt-intake-") as neutral:
            p = subprocess.run([sys.executable, "-I", "-c", SECRETS_WORKER, tool],
                               input=json.dumps(req), capture_output=True, text=True,
                               timeout=timeout, cwd=neutral)
    except subprocess.TimeoutExpired:
        return [], None, "credential scan %s after %d s" % (TIMEOUT_WORDS, int(timeout))
    except (OSError, subprocess.SubprocessError) as exc:
        return [], None, "credential scan could not run: %s" % exc.__class__.__name__
    try:
        doc = json.loads(p.stdout)
    except ValueError:
        # stderr from gt_secrets' fatal() carries no value by its own contract; show one line.
        lines = (p.stderr or "").strip().splitlines()
        why = clean_name(lines[-1] if lines else "no output", 200)
        return [], None, "credential scan could not run (exit %d): %s" % (p.returncode, why)
    found = [(f["path"], int(f["line"]), str(f["rule"])) for f in doc.get("findings", [])]
    summ = doc.get("summary", {})
    problem = None
    if p.returncode not in (0, 1):
        problem = "credential scan incomplete: %d pack problem(s), %d unreadable file(s)" % (
            sum(1 for x in doc.get("notes", []) if str(x).startswith("PROBLEM")),
            int(summ.get("unreadable", 0)))
    return found, summ, problem


# -- dependency manifests: what an advisory lookup may be asked about (0.23.0, D6) -------------------
# Pure text work: no network, no file write. Used only when the OSV lookup is on (section 2 of the
# design); with it off nothing here runs, so a scan's results equal the scan without it.
ECOSYSTEMS = ("PyPI", "npm", "Go", "crates.io")
MAX_MANIFESTS = 200
MAX_PINS = 5000
MAX_NAME = 100
MAX_VERSION = 64
EXAMPLE_DIRS = frozenset(("example", "examples", "sample", "samples", "demo", "demos", "docs", "doc",
                          "tutorial", "tutorials", "cookbook", "template", "templates",
                          "quickstart"))
DEV_DIRS = frozenset(("test", "tests", "testing", "__tests__", "fixtures", "e2e", "benchmark",
                      "benchmarks", "dev", "scripts", "tools"))
_DEV_REQ = re.compile(r"^(?:requirements[-_.](?:dev|test|tests|lint|docs|ci)|dev-requirements|"
                      r"test-requirements)", re.I)
_REQ_NAME = re.compile(r"^(?:[\w.-]*requirements[\w.-]*)\.(?:txt|in)$|^requirements/[\w.-]+\.txt$", re.I)
# a name or version is sent only when it fits one of these; nothing is escaped into the body
# (\Z, not $: a `$` also matches before a trailing newline)
_NAME_RX = {"PyPI": re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?\Z"),
            "npm": re.compile(r"^(?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*\Z"),
            "crates.io": re.compile(r"^[A-Za-z0-9_-]+\Z"),
            "Go": re.compile(r"^[A-Za-z0-9._~/-]+\Z")}
_VER_RX = {"PyPI": re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+!_-]*\Z"),
           "npm": re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]+)?\Z"),
           "crates.io": re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]+)?\Z"),
           "Go": re.compile(r"^v\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]+)?\Z")}
GO_PUBLIC = ("github.com/", "golang.org/x/", "gopkg.in/", "google.golang.org/", "k8s.io/",
             "go.uber.org/")
NPM_DEFAULT = "https://registry.npmjs.org"
CRATES_SOURCES = ("registry+https://github.com/rust-lang/crates.io-index",
                  "sparse+https://index.crates.io/")


def label_manifest(rel, dep_section=None):
    """-> "runtime" | "dev" | "example" for a pin found in manifest `rel`; first match wins:
    an examples/docs-like folder, then a test/dev-like folder or file, then the section the pin sits
    in (dep_section "runtime"/"lock-direct" or "dev"/"lock-other"), then the default: a requirements
    file is runtime, anything unknown is dev. A lock entry is runtime only when `dep_section` says it
    is a direct runtime dependency (the parser works that out from the sibling manifest)."""
    parts = rel.replace("\\", "/").lower().split("/")
    dirs, fn = parts[:-1], parts[-1]
    if any(d in EXAMPLE_DIRS for d in dirs):
        return "example"
    if any(d in DEV_DIRS for d in dirs) or _DEV_REQ.match(fn):
        return "dev"
    if dep_section in ("runtime", "lock-direct"):
        return "runtime"
    if dep_section in ("dev", "lock-other"):
        return "dev"
    if dep_section is None and (_REQ_NAME.match(fn) or (dirs[-1:] == ["requirements"]
                                                        and fn.endswith(".txt"))):
        return "runtime"
    return "dev"


def manifest_kind(rel):
    """-> the parser name for a dependency manifest or lock file, or None."""
    fn = rel.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if _REQ_NAME.match(fn) or (rel.replace("\\", "/").lower().rsplit("/", 2)[-2:-1] == ["requirements"]
                                and fn.endswith(".txt")):
        return "requirements"
    return {"package.json": "package.json", "package-lock.json": "package-lock",
            "yarn.lock": "yarn.lock", "pnpm-lock.yaml": "pnpm-lock", "pyproject.toml": "pyproject",
            "poetry.lock": "poetry.lock", "uv.lock": "uv.lock", "go.mod": "go.mod",
            "cargo.toml": "Cargo.toml", "cargo.lock": "Cargo.lock"}.get(fn)


def config_candidate(rel):
    """True for a file that may configure a non-default index or registry (or GOPRIVATE/GOFLAGS)."""
    n = rel.replace("\\", "/").lower()
    fn = n.rsplit("/", 1)[-1]
    return (fn in ("pip.conf", "pip.ini", ".npmrc", ".yarnrc", ".yarnrc.yml", "uv.toml", "go.env",
                   ".envrc", ".env", "makefile", "dockerfile", "config", "config.toml")
            or fn.endswith((".sh", ".mk", ".yml", ".yaml")) or fn.startswith(".npmrc")) \
        and (fn not in ("config", "config.toml") or "/.cargo/" in "/" + n)


def _norm_py(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def _strip_comment(line):
    """The line without a trailing ` # comment` -- linear (a `\\s+#.*$` regex is quadratic on whitespace)."""
    cut = [i for i in (line.find(" #"), line.find("\t#")) if i >= 0]
    return (line[:min(cut)] if cut else line).strip()


MAX_LINE = 4096              # a longer line in a manifest or config file is not read (and costs nothing)
MAX_CONFIG_BYTES = 32 * 1024 * 1024
# environment names that point an installer at another index or registry; found in any collected file
# (a CI yml, a Dockerfile, a .env): the ecosystem they belong to is then treated as privately sourced
_ENV_SOURCES = re.compile(
    r"\b(?:(PIP_(?:EXTRA_)?INDEX_URL|PIP_FIND_LINKS|UV_(?:EXTRA_|DEFAULT_)?INDEX(?:_URL)?|UV_FIND_LINKS|"
    r"POETRY_REPOSITORIES|PDM_[A-Z_]*INDEX[A-Z_]*)|"
    r"(NPM_CONFIG_REGISTRY|YARN_NPM_REGISTRY_SERVER|NPM_CONFIG_@[A-Z0-9_]+:REGISTRY)|"
    r"(CARGO_REGISTRIES_[A-Z0-9_]+|CARGO_SOURCE_[A-Z0-9_]+)|"
    r"(GOPRIVATE|GOFLAGS|GOPROXY|GONOPROXY|GONOSUMDB|GOINSECURE))\b", re.I)
_PIP_KEY = re.compile(r"\s*(?:index[-_]url|extra[-_]index[-_]url|find[-_]links)\s*=", re.I)
_PY_SOURCE = re.compile(r"\s*(?:\[\[tool\.(?:poetry\.source|uv\.index|pdm\.source|rye\.sources)\]\]|\[\[index\]\]|"
                        r"\[tool\.uv\.sources\]|(?:index[-_]url|extra[-_]index[-_]url|find[-_]links)\s*=)", re.I)
_CARGO_SRC = re.compile(r"\s*\[(?:registries|source)\b")


class _Deadline(Exception):
    pass


def _past(deadline_at):
    return deadline_at is not None and time.perf_counter() >= deadline_at


def _private_sources(files, deadline_at=None):
    """-> {"PyPI","npm","crates.io","Go": bool, "scopes": set} -- does the tree configure a
    non-default index or registry? Then EVERY pin of that ecosystem is skipped (privacy filter 2).
    Every match is per line (a capped line), so no input makes it more than linear."""
    pr = {"PyPI": False, "npm": False, "crates.io": False, "Go": False, "scopes": set()}
    for rel, text in files.items():
        if _past(deadline_at):
            raise _Deadline()
        n = rel.replace("\\", "/").lower()
        fn = n.rsplit("/", 1)[-1]
        for m in _ENV_SOURCES.finditer(text):
            pr["PyPI" if m.group(1) else "npm" if m.group(2) else "crates.io" if m.group(3) else "Go"] = True
        kind = manifest_kind(rel)
        lines = [l for l in text.splitlines() if len(l) <= MAX_LINE]
        if kind == "requirements":
            for line in lines:
                if re.match(r"\s*(?:--index-url|--extra-index-url|--find-links|-i|-f)(?:\s|=)", line, re.I):
                    pr["PyPI"] = True
        elif fn in ("pip.conf", "pip.ini"):
            if any(_PIP_KEY.match(l) for l in lines):
                pr["PyPI"] = True
        elif fn.startswith(".npmrc") or fn in (".yarnrc", ".yarnrc.yml"):
            for line in lines:
                m = re.match(r"\s*(@[\w.~-]+):registry\s*[=:]", line)
                if m:
                    pr["scopes"].add(m.group(1))
                    continue
                m = re.match(r"\s*(?:registry\s*[=\s]|npmRegistryServer\s*:)\s*[\"']?([^\s\"']+)", line)
                if m and m.group(1).rstrip("/") != NPM_DEFAULT:
                    pr["npm"] = True
                if re.match(r"\s*npmScopes\s*:", line):
                    pr["npm"] = True
        elif fn in ("pyproject.toml", "uv.toml"):
            if any(_PY_SOURCE.match(l) for l in lines):
                pr["PyPI"] = True
        elif n.endswith((".cargo/config", ".cargo/config.toml")):
            if any(_CARGO_SRC.match(l) for l in lines):
                pr["crates.io"] = True
    return pr


# -- a conservative TOML reader: sections and single-line `key = value` only --------------------------
_TOML_KV = re.compile(r"\s*(\"[^\"]+\"|[\w.-]+)\s*=(.*)\Z")


def _toml_header(line):
    """-> ("[" | "[[", name) for a table header line, else None. No regex: linear on any input."""
    t = line.strip()
    if not t.startswith("[") or len(t) > MAX_LINE:
        return None
    arr = t.startswith("[[")
    body = t[2:] if arr else t[1:]
    k = body.find("]")
    if k < 0:
        return None
    name, rest = body[:k].strip(), body[k + 1:]
    if arr:
        if not rest.startswith("]"):
            return None
        rest = rest[1:]
    rest = rest.strip()
    if not name or (rest and not rest.startswith("#")):
        return None
    return ("[[" if arr else "[", name)


def _toml_blocks(text):
    """-> [(section, is_array_table, [(lineno, key, value_text)])]"""
    blocks = [("", False, [])]
    for no, line in enumerate(text.splitlines(), 1):
        if len(line) > MAX_LINE:
            continue
        h = _toml_header(line)
        if h:
            blocks.append((h[1].strip('"'), h[0] == "[[", []))
            continue
        m = _TOML_KV.match(line)
        if m:
            blocks[-1][2].append((no, m.group(1).strip('"'), m.group(2).strip()))
    return blocks


def _tstr(v):
    m = re.match(r"^\"([^\"]*)\"", v) or re.match(r"^'([^']*)'", v)
    return m.group(1) if m else None


def _find_line(lines, name):
    for no, line in enumerate(lines, 1):
        if name in line:
            return no
    return 0


def _pep508(spec):
    """-> (name, version or None, pinned) for a requirement string; None for an option or blank."""
    spec = _strip_comment(spec.split(";", 1)[0] if not spec.lstrip().startswith("-") else spec)
    if not spec or spec.startswith("-"):
        return None
    m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(.*)$", spec)
    if not m:
        return ("", None, False)
    name, rest = m.group(1), m.group(2).strip()
    pm = re.match(r"^===?\s*([^\s,;]+)\s*$", rest)
    if pm and "*" not in pm.group(1):
        return (name, pm.group(1), True)
    return (name, None, False)


def _cand(rel, line, eco, name, version, section, private=False):
    return {"file": rel, "line": line, "eco": eco, "name": name, "version": version,
            "section": section, "private": private}


# -- parsers: each returns [candidate]; a manifest's entries carry their section --------------------
_HASH_RX = re.compile(r"^=?(?:sha256|sha384|sha512):[0-9A-Fa-f]{32,128}\Z")


def _p_requirements(rel, text, files, memo):
    out = []
    joined, buf, start = [], "", 0
    for no, line in enumerate(text.splitlines(), 1):
        if not buf:
            start = no
        if line.rstrip().endswith("\\"):
            buf += line.rstrip()[:-1] + " "
            continue
        joined.append((start, buf + line))
        buf = ""
    for no, line in joined:
        s = _strip_comment(line)
        if not s:
            continue
        if s.startswith("-"):
            if re.match(r"-e(?:\s|=)|--editable\b", s):               # an editable tree is not a pin
                out.append(_cand(rel, no, "PyPI", "", None, None))
            continue
        if "://" in s or " @ " in s:
            out.append(_cand(rel, no, "PyPI", "", None, None))
            continue
        # pip-compile --generate-hashes: `name==1.2 --hash=sha256:... \\` (several), markers either side.
        # The options are cut off before the specifier is read; a --hash that is not an algorithm and a
        # hex digest is flagged (a note) and ignored -- the pin itself is still the validated ==version.
        bad_hash = False
        k = s.find(" --")
        if k >= 0:
            opts, s = s[k:], s[:k].strip()
            bad_hash = any(not _HASH_RX.match(t[7:]) for t in opts.replace(";", " ").split()
                           if t.startswith("--hash"))
        r = _pep508(s)
        if r and r[0]:
            c = _cand(rel, no, "PyPI", r[0], r[1], None)
            c["bad_hash"] = bad_hash
            out.append(c)
    return out


def _p_package_json(rel, text, files, memo):
    doc = json.loads(text)
    out = []
    if not isinstance(doc, dict):
        return out
    for sec, tag in (("dependencies", "runtime"), ("devDependencies", "dev"),
                     ("peerDependencies", "dev"), ("optionalDependencies", "dev")):
        deps = doc.get(sec)
        if isinstance(deps, dict):
            for name, ver in deps.items():
                v = ver if isinstance(ver, str) and _VER_RX["npm"].match(ver) else None
                out.append(_cand(rel, 0, "npm", str(name), v, tag))
    return out


def _direct(files, rel, kind, memo):
    """names a sibling manifest of kind `kind` (next to `rel`) declares as RUNTIME dependencies."""
    d = rel.rsplit("/", 1)[0] + "/" if "/" in rel else ""
    key = (d, kind)
    if key not in memo:
        names = set()
        mf = d + {"package.json": "package.json", "pyproject": "pyproject.toml",
                  "Cargo.toml": "Cargo.toml"}[kind]
        if mf in files:
            try:
                for c in PARSERS[kind](mf, files[mf], files, memo):
                    if c["section"] == "runtime":
                        names.add(_norm_py(c["name"]) if kind == "pyproject" else c["name"])
            except Exception:                                      # noqa: BLE001
                pass
        memo[key] = names
    return memo[key]


def _is_https_npm(url):
    return bool(re.match(r"^https://registry\.(?:npmjs\.org|yarnpkg\.com)/", url or ""))


def _p_package_lock(rel, text, files, memo):
    doc = json.loads(text)
    direct = _direct(files, rel, "package.json", memo)
    out = []
    if not isinstance(doc, dict):
        return out
    pk = doc.get("packages")
    if isinstance(pk, dict):
        for key, ent in pk.items():
            if not key or not isinstance(ent, dict) or "node_modules/" not in key:
                continue
            name = key.rsplit("node_modules/", 1)[1]
            top = key.count("node_modules/") == 1
            res = ent.get("resolved")
            out.append(_cand(rel, 0, "npm", name, ent.get("version") if isinstance(ent.get("version"), str) else None,
                             "lock-direct" if top and name in direct and not ent.get("dev") else "lock-other",
                             private=bool(res) and not _is_https_npm(str(res))))
    else:
        def walk(deps, top):
            for name, ent in (deps or {}).items():
                if not isinstance(ent, dict):
                    continue
                res = ent.get("resolved")
                out.append(_cand(rel, 0, "npm", name, ent.get("version") if isinstance(ent.get("version"), str) else None,
                                 "lock-direct" if top and name in direct and not ent.get("dev") else "lock-other",
                                 private=bool(res) and not _is_https_npm(str(res))))
                walk(ent.get("dependencies"), False)
        walk(doc.get("dependencies"), True)
    return out


def _p_yarn_lock(rel, text, files, memo):
    direct = _direct(files, rel, "package.json", memo)
    out, cur = [], None
    for no, line in enumerate(text.splitlines(), 1):
        if line and not line[0].isspace() and not line.startswith("#") and line.rstrip().endswith(":"):
            first = line.rstrip()[:-1].split(",")[0].strip().strip('"')
            at = first.rfind("@")
            name = first[:at] if at > 0 else first
            cur = _cand(rel, no, "npm", name, None, "lock-direct" if name in direct else "lock-other")
            out.append(cur)
        elif cur is not None:
            m = re.match(r"^\s+version:?\s+\"?([^\"\s]+)\"?\s*$", line)
            if m:
                cur["version"] = m.group(1)
            m = re.match(r"^\s+resolved:?\s+\"?([^\"\s]+)\"?\s*$", line)
            if m and not _is_https_npm(m.group(1)):
                cur["private"] = True
    return out


def _p_pnpm_lock(rel, text, files, memo):
    direct = _direct(files, rel, "package.json", memo)
    out, inpk = [], False
    for no, line in enumerate(text.splitlines(), 1):
        if line[:1].strip():
            inpk = line.startswith("packages:")
            continue
        if not inpk or not line.startswith("  ") or line[2:3].isspace() or len(line) > MAX_LINE:
            continue
        key = line.strip()
        if not key.endswith(":"):
            continue
        key = key[:-1].strip().strip("'\"").lstrip("/")
        key = key.split("(", 1)[0]                     # a peer-dependency suffix
        name, at, ver = key.rpartition("@")
        if at and name and ver[:1].isdigit():
            out.append(_cand(rel, no, "npm", name, ver, "lock-direct" if name in direct else "lock-other"))
    return out


def _py_section_deps(doc, text):
    """-> [(name, version or None, section)] from a parsed pyproject (project, poetry, groups, uv)."""
    out = []

    def req(spec, sec):
        if isinstance(spec, str):
            r = _pep508(spec)
            if r and r[0]:
                out.append((r[0], r[1], sec))
    proj = doc.get("project") or {}
    for s in proj.get("dependencies") or []:
        req(s, "runtime")
    for group in (proj.get("optional-dependencies") or {}).values():
        for s in group or []:
            req(s, "dev")
    for group in (doc.get("dependency-groups") or {}).values():
        for s in group or []:
            req(s, "dev")
    tool = doc.get("tool") or {}
    for s in (tool.get("uv") or {}).get("dev-dependencies") or []:
        req(s, "dev")

    def poetry(table, sec):
        for name, v in (table or {}).items():
            if name.lower() == "python":
                continue
            ver = v if isinstance(v, str) else (v.get("version") if isinstance(v, dict) else None)
            pinned = isinstance(ver, str) and re.match(r"^==\s*[^\s,*]+$", ver)
            out.append((name, ver.replace("=", "").strip() if pinned else None, sec))
    po = tool.get("poetry") or {}
    poetry(po.get("dependencies"), "runtime")
    poetry(po.get("dev-dependencies"), "dev")
    for gname, g in (po.get("group") or {}).items():
        poetry((g or {}).get("dependencies"), "runtime" if gname == "main" else "dev")
    return out


def _pyproject_fallback(text):
    """No tomllib (Python < 3.11): only [project] dependencies = [ "..." ] and poetry's name = "==x"."""
    out, sec, inlist = [], "", False
    for line in text.splitlines():
        if len(line) > MAX_LINE:
            continue
        h = _toml_header(line)
        if h:
            sec, inlist = h[1], False
            continue
        if sec == "project":
            if re.match(r"^\s*dependencies\s*=\s*\[", line):
                inlist = True
            if inlist:
                rest = line.split("=", 1)[1] if re.match(r"^\s*dependencies\s*=", line) else line
                for s in re.findall(r"\"([^\"]+)\"|'([^']+)'", rest):
                    r = _pep508(s[0] or s[1])
                    if r and r[0]:
                        out.append((r[0], r[1], "runtime"))
                if "]" in line:
                    inlist = False
        elif sec == "tool.poetry.dependencies":
            m = _TOML_KV.match(line)
            if m and m.group(1).lower() != "python":
                v = _tstr(m.group(2).strip())
                pinned = v is not None and re.match(r"^==\s*[^\s,*]+$", v)
                out.append((m.group(1).strip('"'), v.replace("=", "").strip() if pinned else None, "runtime"))
        elif sec.startswith(("tool.poetry.group", "project.optional", "dependency-groups")):
            for s in re.findall(r"\"([^\"]+)\"", line):
                r = _pep508(s)
                if r and r[0]:
                    out.append((r[0], r[1], "dev"))
    return out


def _p_pyproject(rel, text, files, memo, use_tomllib=True):
    lines = text.splitlines()
    try:
        if not use_tomllib:
            raise ImportError
        import tomllib
        rows = _py_section_deps(tomllib.loads(text), text)
    except ImportError:
        rows = _pyproject_fallback(text)
    return [_cand(rel, _find_line(lines, n), "PyPI", n, v, s) for n, v, s in rows]


def _p_py_lock(rel, text, files, memo, kind):
    direct = _direct(files, rel, "pyproject", memo)
    out = []
    for sec, arr, kv in _toml_blocks(text):
        if not (arr and sec == "package"):
            continue
        d = {k: v for _n, k, v in kv}
        name, ver = _tstr(d.get("name", "")), _tstr(d.get("version", ""))
        if not name:
            continue
        line = kv[0][0] if kv else 0
        src = d.get("source")
        private = False
        if kind == "uv.lock" and src:
            private = not re.match(r"^\{\s*registry\s*=\s*\"https://pypi\.org/simple/?\"\s*\}$", src)
        out.append(_cand(rel, line, "PyPI", name, ver,
                         "lock-direct" if _norm_py(name) in direct else "lock-other", private))
    if kind == "poetry.lock":                  # a [package.source] sub-table = not the default index
        if any(l.strip() == "[package.source]" for l in text.splitlines() if len(l) <= MAX_LINE):
            # conservative: any non-default source in a poetry lock marks every entry private
            for c in out:
                c["private"] = True
    return out


def _p_go_mod(rel, text, files, memo):
    out, replaced = [], set()
    block = None
    for no, raw in enumerate(text.splitlines(), 1):
        indirect = bool(re.search(r"//\s*indirect\b", raw))
        s = raw.split("//", 1)[0].strip()
        if not s:
            continue
        if block:
            if s == ")":
                block = None
                continue
            if block == "replace":
                replaced.add(s.split()[0])
            elif block == "require":
                p = s.split()
                if len(p) >= 2:
                    out.append(_cand(rel, no, "Go", p[0], p[1], "lock-other" if indirect else "runtime"))
            continue
        m = re.match(r"^(require|replace|exclude|retract|tool|godebug)\s*\($", s)
        if m:
            block = m.group(1)
            continue
        m = re.match(r"^require\s+(\S+)\s+(\S+)$", s)
        if m:
            out.append(_cand(rel, no, "Go", m.group(1), m.group(2), "lock-other" if indirect else "runtime"))
        m = re.match(r"^replace\s+(\S+)", s)
        if m:
            replaced.add(m.group(1))
    for c in out:
        if c["name"] in replaced:
            c["private"] = True
    return out


def _p_cargo_toml(rel, text, files, memo):
    out = []
    for sec, arr, kv in _toml_blocks(text):
        base = sec.split(".", 1)[0]
        tag = "runtime" if sec == "dependencies" else "dev"
        if sec in ("dependencies", "dev-dependencies", "build-dependencies") or (
                sec.startswith("target.") and sec.endswith("dependencies")):
            for no, k, v in kv:
                ver = _tstr(v)
                priv = False
                if ver is None and v.startswith("{"):
                    m = re.search(r"\bversion\s*=\s*\"([^\"]+)\"", v)
                    ver = m.group(1) if m else None
                    priv = bool(re.search(r"\b(?:registry|git|path)\s*=", v))
                name = k.split(".")[0]
                exact = ver[1:].strip() if ver and ver.startswith("=") else None
                out.append(_cand(rel, no, "crates.io", name, exact, tag, priv))
        elif base in ("dependencies", "dev-dependencies", "build-dependencies") and "." in sec:
            d = {k: v for _n, k, v in kv}
            ver = _tstr(d.get("version", ""))
            exact = ver[1:].strip() if ver and ver.startswith("=") else None
            priv = any(k in d for k in ("registry", "git", "path"))
            out.append(_cand(rel, kv[0][0] if kv else 0, "crates.io", sec.split(".", 1)[1], exact,
                             "runtime" if base == "dependencies" else "dev", priv))
    return out


def _p_cargo_lock(rel, text, files, memo):
    direct = _direct(files, rel, "Cargo.toml", memo)
    out = []
    for sec, arr, kv in _toml_blocks(text):
        if not (arr and sec == "package"):
            continue
        d = {k: v for _n, k, v in kv}
        name, ver, src = _tstr(d.get("name", "")), _tstr(d.get("version", "")), _tstr(d.get("source", ""))
        if not name or src is None:                   # a workspace member has no source: not a registry pin
            continue
        out.append(_cand(rel, kv[0][0] if kv else 0, "crates.io", name, ver,
                         "lock-direct" if name in direct else "lock-other",
                         private=src not in CRATES_SOURCES))
    return out


PARSERS = {"requirements": _p_requirements, "package.json": _p_package_json,
           "package-lock": _p_package_lock, "yarn.lock": _p_yarn_lock, "pnpm-lock": _p_pnpm_lock,
           "pyproject": _p_pyproject, "go.mod": _p_go_mod, "Cargo.toml": _p_cargo_toml,
           "Cargo.lock": _p_cargo_lock,
           "poetry.lock": lambda r, t, f, m: _p_py_lock(r, t, f, m, "poetry.lock"),
           "uv.lock": lambda r, t, f, m: _p_py_lock(r, t, f, m, "uv.lock")}


def _admit_reason(c, priv):
    """-> None when a candidate may be sent, else the counter that records why not."""
    if not c["name"] or not c["version"]:
        return "skipped_unpinned"
    eco, name, ver = c["eco"], c["name"], c["version"]
    if c["private"] or priv.get(eco) or (eco == "npm" and name.startswith("@")
                                         and name.split("/", 1)[0] in priv["scopes"]):
        return "skipped_private_source"
    if len(name) > MAX_NAME or len(ver) > MAX_VERSION:
        return "skipped_other"
    if not (_NAME_RX[eco].match(name) and _VER_RX[eco].match(ver)):
        return "skipped_other"
    if eco == "Go" and not name.startswith(GO_PUBLIC):
        return "skipped_other"
    return None


_TOML_KINDS = frozenset(("pyproject", "poetry.lock", "uv.lock", "Cargo.toml", "Cargo.lock"))


def _cap_lines(rel, text):
    """A line over MAX_LINE is blanked (its number kept): no parser meets a hostile megabyte line."""
    if rel.lower().endswith(".json") or len(text) > SIZE_CAP:      # (an over-size file is refused whole)
        return text
    parts = text.split("\n")
    if all(len(l) <= MAX_LINE for l in parts):
        return text
    return "\n".join(l if len(l) <= MAX_LINE else "" for l in parts)


def parse_manifests(files, cred_lines=(), cred_files=(), deadline_at=None, config_incomplete=False):
    """files: {relative path: text} (manifests plus config files). -> {"pins": [...], the
    skipped_* counters, "parse_notes": [...]}. A pin is {file,line,eco,name,version,label}; it is
    built only from validated fields. cred_lines: {(rel, line)} the credential scan flagged -- a pin
    on such a line is dropped (privacy filter 5); cred_files: files with any credential finding
    (for formats whose pins carry no line number, and for TOML files, where a token can sit on a line
    below the name). deadline_at: a time.perf_counter() value; past it parsing stops, "timed_out" is
    set and no pin is returned. config_incomplete: some config file was not read, so no ecosystem is
    known to use the default source and every pin is skipped as private."""
    out = {"pins": [], "skipped_unpinned": 0, "skipped_private_source": 0, "skipped_other": 0,
           "parse_notes": [], "timed_out": False}
    # a config line too long to read could hold the index setting: the config is then unread
    for rel, text in files.items():
        if (config_candidate(rel) or manifest_kind(rel) == "requirements") and not rel.lower().endswith(".json") \
                and len(text) <= SIZE_CAP and any(len(l) > MAX_LINE for l in text.split("\n")):
            config_incomplete = True
            break
    files = {rel: _cap_lines(rel, text) for rel, text in files.items()}
    try:
        priv = _private_sources(files, deadline_at)
    except _Deadline:
        out["timed_out"] = True
        out["parse_notes"].append("manifest reading stopped at the scan deadline")
        return out
    if config_incomplete:
        priv.update({"PyPI": True, "npm": True, "crates.io": True, "Go": True})
        out["parse_notes"].append("some config files were not read (size cap): no dependency was looked up")
    memo = {}
    best = {}
    kinds = [(rel, manifest_kind(rel)) for rel in sorted(files)]
    kinds = [(r, k) for r, k in kinds if k]
    if len(kinds) > MAX_MANIFESTS:
        out["parse_notes"].append("%d manifests found; only the first %d were read for advisory lookup"
                                  % (len(kinds), MAX_MANIFESTS))
        kinds = kinds[:MAX_MANIFESTS]
    npins = 0
    for rel, kind in kinds:
        if _past(deadline_at):
            out["timed_out"] = True
            out["pins"], best = [], {}
            out["parse_notes"].append("manifest reading stopped at the scan deadline")
            return out
        text = files[rel]
        if len(text) > SIZE_CAP:
            out["parse_notes"].append("%s: manifest not parsed for advisory lookup" % display(rel))
            continue
        try:
            cands = PARSERS[kind](rel, text, files, memo)
        except Exception:                                          # noqa: BLE001 - hostile input
            out["parse_notes"].append("%s: manifest not parsed for advisory lookup" % display(rel))
            continue
        if any(c.get("bad_hash") for c in cands):
            out["parse_notes"].append("%s: malformed --hash option" % display(rel))
        for c in cands:
            if npins >= MAX_PINS:
                out["skipped_other"] += 1
                continue
            why = _admit_reason(c, priv)
            if why is None and ((c["line"] and (rel, c["line"]) in cred_lines)
                                or (not c["line"] and rel in cred_files)
                                or (kind in _TOML_KINDS and rel in cred_files)):
                why = "skipped_other"
            if why:
                out[why] += 1
                continue
            npins += 1
            label = label_manifest(rel, c["section"])
            key = (c["eco"], c["name"], c["version"])
            pin = {"file": rel, "line": c["line"], "eco": c["eco"], "name": c["name"],
                   "version": c["version"], "label": label}
            rank = {"runtime": 0, "dev": 1, "example": 2}[label]
            if key not in best or rank < best[key][0]:        # the same pin is reported once, as runtime
                best[key] = (rank, pin)
    out["pins"] = [p for _r, p in sorted(best.values(), key=lambda t: (t[1]["file"], t[1]["line"], t[1]["name"]))]
    if npins >= MAX_PINS:
        out["parse_notes"].append("more than %d pins; the rest were not read for advisory lookup" % MAX_PINS)
    return out


# -- the OSV lookup: opt-in, one HTTPS POST per batch, ids back and nothing else (0.23.0, D6) ---------
OSV_URL = "https://api.osv.dev/v1/querybatch"
OSV_HOST = "api.osv.dev"
OSV_TIMEOUT = 10             # seconds for one request, and for each read of its answer
OSV_BUDGET = 25              # seconds for the whole lookup
OSV_BATCH = 1000
OSV_MAX_BATCHES = 5
OSV_MAX_BODY = 8 * 1024 * 1024
OSV_MAX_IDS = 20
OSV_ID_RX = re.compile(r"^[A-Za-z0-9._:-]{3,64}\Z")
OSV_STATUSES = ("ok", "off", "offline", "timeout", "tls-error", "http-error", "bad-response",
                "skipped-strict")


class OsvResult(dict):
    """{(eco, name, version): {"ids": [...], "partial": bool}} plus how far the lookup got."""
    batches = 0
    not_looked_up = 0


def _make_opener():
    """The production opener: no proxy from the environment (HTTPS_PROXY cannot divert it) and no
    redirect followed. Factored out so a test can run the REAL one against a loopback server."""
    import urllib.error
    import urllib.request

    class Refuse(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), Refuse())


def _check_url(url):
    """Only https to api.osv.dev (a test points OSV_URL at loopback and patches this one check)."""
    from urllib.parse import urlsplit
    u = urlsplit(url)
    if u.scheme != "https" or u.hostname != OSV_HOST:
        raise ValueError("refused: not https://%s" % OSV_HOST)


def _osv_error_status(exc):
    import socket
    import ssl
    import urllib.error
    if isinstance(exc, urllib.error.HTTPError):
        return "http-error"
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, ssl.SSLError):
        return "tls-error"
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "timeout"
    return "offline"


def _osv_post(body, opener, timeout, stop_at):
    """-> (parsed JSON, None) or (None, status). The answer is read under a WALL-CLOCK cap and a
    size cap: urllib's timeout bounds one read, not a body fed a byte at a time."""
    import http.client
    import urllib.request
    req = urllib.request.Request(OSV_URL, data=body, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": "gt-intake-scan"})
    try:
        resp = opener.open(req, timeout=timeout)
        code = getattr(resp, "status", None) or resp.getcode()
        if code != 200:
            return None, "http-error"
        chunks, size = [], 0
        take = getattr(resp, "read1", None) or resp.read       # read1: return what has arrived, not 64 KB
        while True:
            if time.monotonic() > stop_at:
                return None, "timeout"
            chunk = take(65536)
            if not chunk:
                break
            size += len(chunk)
            if size > OSV_MAX_BODY:
                return None, "bad-response"
            chunks.append(chunk)
        try:
            resp.close()
        except Exception:                                          # noqa: BLE001
            pass
    except http.client.HTTPException:          # IncompleteRead, LineTooLong ... are not OSErrors
        return None, "bad-response"
    except (OSError, ValueError) as exc:       # URLError, HTTPError, ssl, socket, timeout are OSErrors
        return None, ("bad-response" if isinstance(exc, ValueError) else _osv_error_status(exc))
    try:
        return json.loads(b"".join(chunks).decode("utf-8")), None
    except (ValueError, RecursionError, MemoryError):
        return None, "bad-response"


def osv_lookup(pins, deadline_left=None, opener=None, stats=None):
    """pins: [{eco, name, version}] already validated by parse_manifests. -> (OsvResult | None, status).
    Failure is advisory: the caller reports no advisories and the verdict and exit code stay as they
    were. A batch that fails after an earlier one succeeded keeps the earlier results. `stats`, when a
    dict, receives "sent" (pairs handed to the opener) and "eco" (their ecosystems), so a disclosure
    can say exactly what was sent. Limit: DNS resolution is outside urllib's timeout, so a blackholed
    resolver can overrun the scan's deadline by the resolver's own timeout."""
    queries, seen = [], set()
    for p in pins:
        k = (p["eco"], p["name"], p["version"])
        if k not in seen:
            seen.add(k)
            queries.append(k)
    out = OsvResult()
    if not queries:
        return out, "ok"
    try:
        _check_url(OSV_URL)
    except ValueError:
        return None, "offline"
    opener = opener or _make_opener()
    t0 = time.monotonic()
    budget = OSV_BUDGET if deadline_left is None else min(OSV_BUDGET, deadline_left)
    stop_at = t0 + budget
    batches = [queries[i:i + OSV_BATCH] for i in range(0, len(queries), OSV_BATCH)]
    if len(batches) > OSV_MAX_BATCHES:
        out.not_looked_up = sum(len(b) for b in batches[OSV_MAX_BATCHES:])
        batches = batches[:OSV_MAX_BATCHES]
    status = "ok"
    for bi, batch in enumerate(batches):
        left = stop_at - time.monotonic()
        if left <= 0:
            status = "timeout"
        else:
            body = json.dumps({"queries": [
                # UNVERIFIED: the "v" of a Go version is dropped on the assumption that OSV's Go
                # advisories use bare semver (osv-scanner does this); not checked against the API docs
                {"package": {"name": n, "ecosystem": e}, "version": v[1:] if e == "Go" else v}
                for e, n, v in batch]}, separators=(",", ":")).encode("utf-8")
            if stats is not None:
                stats["sent"] = stats.get("sent", 0) + len(batch)
                stats.setdefault("eco", set()).update(e for e, _n, _v in batch)
            doc, status_fail = _osv_post(body, opener, min(OSV_TIMEOUT, left), stop_at)
            if status_fail is None:
                res = doc.get("results") if isinstance(doc, dict) else None
                if not isinstance(res, list) or len(res) != len(batch) or \
                        not all(isinstance(r, dict) for r in res):
                    status_fail = "bad-response"
            status = status_fail or "ok"
        if status != "ok":
            out.not_looked_up += sum(len(b) for b in batches[bi:])
            return (out if out else None), status
        out.batches += 1
        for key, r in zip(batch, res):
            ids = []
            vulns = r.get("vulns")
            for v in vulns if isinstance(vulns, list) else []:
                vid = v.get("id") if isinstance(v, dict) else None
                if isinstance(vid, str) and OSV_ID_RX.match(vid) and vid not in ids:
                    ids.append(vid)
            if ids or r.get("next_page_token"):
                out[key] = {"ids": sorted(ids)[:OSV_MAX_IDS], "partial": "next_page_token" in r}
    return out, "ok"


def _real_home():
    """The invoking account's own home (not $HOME): where the real lockdown state lives."""
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_dir
    except Exception:                                              # noqa: BLE001 - Windows has no pwd
        return os.path.expanduser("~")


def _lookup_gate():
    """-> (enabled, status, reason). Every gate must hold; any doubt is off (design 2.3)."""
    try:
        if HERE not in sys.path:          # under `python -I` the scripts folder is not on the path
            sys.path.insert(0, HERE)
        import gt_settings
        if gt_settings.get("intake_cve_lookup") != "on":
            return False, "off", "advisory lookup off: intake_cve_lookup is off"
        if not gt_settings._is_real_config():
            return False, "off", "advisory lookup off: not the real config"
    except Exception:                                              # noqa: BLE001 - unknown means off
        return False, "off", "advisory lookup off: intake_cve_lookup could not be read"
    try:
        import gt_lockdown
        level = gt_lockdown.current(_real_home())   # never the HOME of a scratch folder
    except Exception:                                              # noqa: BLE001 - unknown means strict
        level = "strict"
    if level not in ("trust-local", "trust-network", "insecure"):
        return False, "skipped-strict", "advisory lookup skipped: lockdown strict"
    return True, "ok", ""


def run_advisories(texts, cred_found, state, depth, root, opener=None, config_incomplete=False):
    """-> the report["advisories"] dict for a gate that passed. Never raises, never touches findings,
    `incomplete` or any status: a failure is a status here and nothing else."""
    adv = {"enabled": True, "requested": True, "status": "ok", "reason": "", "disclosure": "",
           "queried": 0, "batches": 0, "skipped_unpinned": 0, "skipped_private_source": 0,
           "skipped_other": 0, "not_looked_up": 0, "parse_notes": [], "pins": []}
    try:
        left = _left(state)
        if left is not None and left <= 0:
            adv["status"] = "timeout"
        else:
            cred_lines = {(rel, line) for rel, line, _rule in cred_found}
            cred_files = {rel for rel, _l, _r in cred_found}
            parsed = parse_manifests(texts, cred_lines, cred_files, state.get("deadline_at"),
                                     config_incomplete)
            for k in ("skipped_unpinned", "skipped_private_source", "skipped_other", "parse_notes"):
                adv[k] = parsed[k]
            pins = parsed["pins"]
            left = _left(state)
            if parsed["timed_out"] or (left is not None and left <= 0):
                adv["status"] = "timeout"
            elif pins:
                keys = sorted({(p["eco"], p["name"], p["version"]) for p in pins})
                stats = {}
                res, status = osv_lookup(pins, left, opener, stats)
                adv["status"] = status
                adv["queried"] = len(keys) - (res.not_looked_up if res is not None else len(keys))
                if res is not None:
                    adv["batches"], adv["not_looked_up"] = res.batches, res.not_looked_up
                if stats.get("sent"):
                    adv["disclosure"] = ("OSV lookup ON: sent %d name+version pairs (ecosystems %s) to "
                                         "api.osv.dev; nothing else left this machine."
                                         % (stats["sent"], ", ".join(sorted(stats["eco"]))))
                for p in pins:
                    hit = (res or {}).get((p["eco"], p["name"], p["version"]))
                    if not hit:
                        continue
                    unit = unit_of(p["file"], depth) if os.path.isdir(root) else "."
                    adv["pins"].append(dict(p, unit=unit, ids=hit["ids"], partial=hit["partial"],
                                            actionable=p["label"] == "runtime" and bool(hit["ids"])))
        if adv["status"] != "ok":
            adv["reason"] = ("advisory lookup did not run (%s); not a pass for dependencies"
                             % adv["status"])
    except Exception:                                              # noqa: BLE001 - never changes a verdict
        adv["status"] = "bad-response"
        adv["parse_notes"].append("advisory lookup failed internally; no advisories reported")
        adv["reason"] = "advisory lookup did not run (bad-response); not a pass for dependencies"
    return adv


def advisory_lines(report):
    """The lines print_text adds for a requested lookup: actionable pins, one summary, the not-a-pass."""
    adv = report.get("advisories")
    if not adv or not adv.get("requested"):
        return []
    lines = []
    if adv["status"] == "off" or adv["status"] == "skipped-strict":
        lines.append(adv["reason"] if adv.get("reason") else "intake_cve_lookup is off")
        return lines
    if adv["status"] != "ok":
        lines.append("OSV lookup did not complete (%s): no advisories reported. This is not a pass "
                     "for dependencies." % adv["status"])
    act = [p for p in adv["pins"] if p["actionable"]]
    other = [p for p in adv["pins"] if not p["actionable"]]
    for p in act[:50]:
        lines.append("ADVISORY runtime %s %s %s: %s%s" % (
            p["eco"], clean_name(p["name"], 100), clean_name(p["version"], 64),
            ", ".join(p["ids"][:5]) + (" ..." if len(p["ids"]) > 5 else ""),
            " (more advisories than shown)" if p["partial"] else "")
            + "  (see osv.dev/%s)" % p["ids"][0])
    if len(act) > 50:
        lines.append("... %d more actionable advisories (use --json)" % (len(act) - 50))
    if other:
        lines.append("%d dev/test/example pin(s) have known advisories (counted, not listed; use --json)"
                     % len(other))
    for n in adv["parse_notes"][:5]:
        lines.append("note: %s" % n)
    return lines


def _read_root_configs(root, mtexts, state):
    """Add the root-level config files (and .cargo/config*) a `--unit X` walk skipped. Read only."""
    try:
        names = [n for n in sorted(os.listdir(root)) if config_candidate(n)]
        names += [".cargo/" + n for n in ("config", "config.toml")
                  if os.path.isfile(os.path.join(root, ".cargo", n))]
    except OSError:
        return
    for rel in names:
        full = os.path.join(root, rel)
        if os.path.islink(full):
            state["cfg_capped"] = True            # a linked config is not followed, so it is unread
            continue
        if rel in mtexts or not os.path.isfile(full):
            continue
        try:
            if os.path.getsize(full) > SIZE_CAP:
                state["cfg_capped"] = True
                continue
            with open(full, "rb") as fh:
                text = decode_text(fh.read())
        except OSError:
            state["cfg_capped"] = True
            continue
        if text is None:
            continue
        if len(mtexts) < 5000 and state["mbytes"] + len(text) <= MAX_CONFIG_BYTES:
            mtexts[rel] = text
            state["mbytes"] += len(text)
        else:
            state["cfg_capped"] = True


# -- the scan ---------------------------------------------------------------------------------
def scan(root, only_unit=None, depth=1, vault=None, deadline=None, cve_lookup=False, opener=None):
    state = {"mbytes": 0, "cfg_capped": False, "skipped_dirs": set(), "links": [], "walked": 0, "truncated": False,
             "deadline_hit": False,
             "deadline_at": None if deadline is None else time.perf_counter() + deadline}
    units = {}
    # the OSV lookup (0.23.0): only when asked for AND every gate holds; then, and only then, the
    # manifests are read a second time for pins. Off, nothing below runs and the report is as before.
    gate = _lookup_gate() if cve_lookup else (False, "off", "")
    mtexts = {}

    def unit(name):
        return units.setdefault(name, {"unit": name, "status": "clean", "files": 0, "scanned": 0,
                                       "binary": 0, "findings": [], "incomplete": []})

    rels = []
    for rel, full in walk(root, only_unit, depth, state):
        u = unit(unit_of(rel, depth) if os.path.isdir(root) else ".")
        u["files"] += 1
        rels.append(rel)
        ext = os.path.splitext(rel)[1].lower()
        if ext in OPAQUE_DOCS:
            u["incomplete"].append("%s: %s content not scanned (document format)"
                                   % (display(rel), ext[1:]))
            continue
        try:
            size = os.path.getsize(full)
            if size > SIZE_CAP:
                u["incomplete"].append("%s: over the %d MB size cap, not scanned"
                                       % (display(rel), SIZE_CAP // (1024 * 1024)))
                continue
            with open(full, "rb") as fh:
                data = fh.read()
        except OSError as exc:
            u["incomplete"].append("%s: unreadable (%s)" % (display(rel), exc.__class__.__name__))
            continue
        if ext == ".key" and (data.startswith(b"PK\x03\x04") or b"-----BEGIN " not in data[:65536]):
            # a PEM key is text and is scanned; a Keynote deck (a zip) or anything else not PEM-shaped
            # is opaque, and decode_text would accept its sparse NULs as "text" and pass it (0.23.0)
            u["incomplete"].append("%s: key content not scanned (document format)" % display(rel))
            continue
        text = decode_text(data)
        if text is None:
            u["binary"] += 1
            continue
        u["scanned"] += 1
        if gate[0] and (manifest_kind(rel) or config_candidate(rel)):
            if len(mtexts) < 5000 and state["mbytes"] + len(text) <= MAX_CONFIG_BYTES:
                mtexts[rel] = text
                state["mbytes"] += len(text)
            elif config_candidate(rel):
                state["cfg_capped"] = True       # a config file unread: no ecosystem is known default
        code = is_code(rel, data[:2])
        hits = list(scan_text(rel, text, code))
        codec = source_codec(data) if code and rel.lower().endswith((".py", ".pyw")) else None
        if codec and codec not in _PLAIN_CODECS:
            try:
                hits += scan_text(rel, data.decode(codec, errors="replace"), code)
            except LookupError:
                u["incomplete"].append("%s: unknown source encoding, not scanned" % display(rel))
            u["findings"].append({"kind": "unsafe-code", "file": display(rel), "line": 1,
                                  "rule": "code.nonstandard-source-encoding"})
        for kind, line, rule in sorted(set(hits), key=lambda h: (h[1], h[2])):
            u["findings"].append({"kind": kind, "file": display(rel), "line": line,
                                  "rule": rule})
        if display(rel) != clean_name(rel):
            u["findings"].append({"kind": "prompt-injection", "file": display(rel), "line": 0,
                                  "rule": "inject.file-name"})

    if gate[0]:
        for rel in state["links"]:                # the walk does not follow links: a linked config is unread
            if config_candidate(rel) or manifest_kind(rel) == "requirements":
                state["cfg_capped"] = True
    if gate[0] and only_unit is not None and os.path.isdir(root):
        _read_root_configs(root, mtexts, state)   # --unit X skips the root files; their index settings still count

    for rel in state["links"]:
        target = os.path.realpath(os.path.join(root, rel))
        inside = target == os.path.realpath(root) or \
            target.startswith(os.path.realpath(root) + os.sep)
        if not inside and (only_unit is None or unit_of(rel, depth) == only_unit):
            unit(unit_of(rel, depth)).setdefault("findings", []).append(
                {"kind": "unsafe-code", "file": display(rel), "line": 0,
                 "rule": "fs.symlink-outside-tree"})

    left = _left(state)
    if left is not None and left <= 0:
        state["deadline_hit"] = True
    if state["deadline_hit"]:
        found, secrets_summary = [], None
        secrets_problem = "credential scan not run: the %g s deadline was reached" % deadline
    else:
        found, secrets_summary, secrets_problem = run_secrets(
            root, rels, vault, SECRETS_TIMEOUT if left is None else min(SECRETS_TIMEOUT, left))
    for rel, line, rule in found:
        u = unit(unit_of(rel, depth) if os.path.isdir(root) else ".")
        u["findings"].append({"kind": "credential", "file": display(rel), "line": line,
                              "rule": rule})
    if secrets_problem:
        for u in units.values():
            u["incomplete"].append(secrets_problem)
    if state["truncated"]:
        for u in units.values():
            u["incomplete"].append("walk stopped at %d files; the rest was not scanned"
                                   % MAX_FILES)
    if state["deadline_hit"]:
        for u in units.values():
            u["incomplete"].append("deadline of %g s reached; the rest was not scanned"
                                   % deadline)

    for u in units.values():
        u["findings"].sort(key=lambda f: (f["file"], f["line"], f["rule"]))
        for f in u["findings"]:
            f["tier"] = classify(f)
        u["timeout"] = sum(1 for w in u["incomplete"] if is_timeout(w))
        u["status"] = "stop" if u["findings"] else (
            "timeout" if u["timeout"] else ("incomplete" if u["incomplete"] else "clean"))
    ordered = sorted(units.values(), key=lambda u: (u["unit"] != ".", u["unit"]))
    report = {"root": os.path.abspath(root), "unit_depth": depth, "only_unit": only_unit,
            "units": ordered, "skipped_dirs": sorted(state["skipped_dirs"]),
            "checks": {"credential": secrets_summary and
                       {"rules": secrets_summary.get("rules"),
                        "scanned": secrets_summary.get("scanned")},
                       "credential_problem": secrets_problem,
                       "unsafe-code": {"rules": RULE_COUNT["unsafe-code"]},
                       "prompt-injection": {"rules": RULE_COUNT["prompt-injection"]}},
            "files": sum(u["files"] for u in ordered),
            "deadline": deadline, "deadline_hit": state["deadline_hit"]}
    if cve_lookup:
        if gate[0]:
            report["advisories"] = run_advisories(mtexts, found, state, depth, root, opener,
                                                    state["cfg_capped"])
            for u in ordered:
                u["advisories"] = [p for p in report["advisories"]["pins"] if p["unit"] == u["unit"]]
        else:
            report["advisories"] = {"enabled": False, "requested": True, "status": gate[1],
                                    "reason": gate[2], "disclosure": "", "queried": 0, "batches": 0,
                                    "skipped_unpinned": 0, "skipped_private_source": 0,
                                    "skipped_other": 0, "not_looked_up": 0, "parse_notes": [],
                                    "pins": []}
    report["score"] = score(report)
    return report


def exit_code(report):
    if any(u["status"] == "stop" for u in report["units"]):
        return FOUND
    if any(u["status"] in ("incomplete", "timeout") for u in report["units"]):
        return CANNOT
    if report.get("deadline_hit"):
        return CANNOT                       # cut short before any unit was reached
    if report["only_unit"] is not None and not report["units"]:
        return CANNOT                       # the named unit does not exist: nothing was scanned
    return CLEAN


def verdict_line(report, code):
    stop = [u["unit"] for u in report["units"] if u["status"] == "stop"]
    inc = [u["unit"] for u in report["units"] if u["status"] in ("incomplete", "timeout")]
    tmo = [u["unit"] for u in report["units"] if u["status"] == "timeout"]
    c = report["checks"]
    cov = "checks: credential (%s), unsafe-code (%d rules), prompt-injection (%d rules); " \
          "%d file(s) in %d unit(s)" % (
              ("%s rules" % c["credential"]["rules"]) if c["credential"] else "DID NOT RUN",
              c["unsafe-code"]["rules"], c["prompt-injection"]["rules"], report["files"],
              len(report["units"]))
    if code == FOUND:
        head = "STOP - findings in %d unit(s): %s" % (len(stop), ", ".join(map(clean_name, stop)))
        if inc:
            head += "; incomplete: %s" % ", ".join(map(clean_name, inc))
    elif code == CANNOT:
        head = "%s - not a pass: %s" % ("TIMEOUT" if tmo or (not inc and report.get("deadline_hit"))
                                        else "INCOMPLETE", ", ".join(map(clean_name, inc)) or (
            "the deadline was reached before any file" if report.get("deadline_hit")
            else "the named unit has no files"))
    else:
        head = "clean"
    return "gt-intake-scan: %s -- %s" % (head, cov)


INGEST_WORDS = {FOUND: "ingest STOPS (exit 1)", CANNOT: "ingest blocked (exit 3)",
                CLEAN: "ingest proceeds (exit 0)"}


def score(report):
    """-> the one score for this scan (0.23.0, D6). Precedence DO NOT INSTALL > INCOMPLETE > CAUTION >
    SAFE; the credential note weighs on the INSTALL verdict only -- the INGEST action is exit_code(),
    unchanged, and is named in the same line. No matched text, no file name: counts and rule ids."""
    finds = [f for u in report["units"] for f in u["findings"]]
    serious = [f for f in finds if f.get("tier", classify(f)) == "serious"]
    cred = [f for f in finds if f["kind"] == "credential"]
    other = [f for f in finds if f.get("tier", classify(f)) != "serious" and f["kind"] != "credential"]
    gaps = {w for u in report["units"] for w in u["incomplete"]}
    tmo = {w for w in gaps if is_timeout(w)}
    adv = report.get("advisories") or {}
    pins = [p for p in adv.get("pins", [])]
    vuln_rt = sum(1 for p in pins if p.get("actionable"))
    vuln_other = sum(1 for p in pins if p.get("ids") and not p.get("actionable"))
    code = exit_code(report)
    n_gaps = len(gaps - tmo)
    has_gap = bool(gaps) or bool(report.get("deadline_hit")) or code == CANNOT
    if serious:
        verdict = "DO NOT INSTALL"
    elif has_gap:
        verdict = "INCOMPLETE"
    elif cred or other or vuln_rt:
        verdict = "CAUTION"
    else:
        verdict = "SAFE"
    timed_out = bool(tmo) or bool(report.get("deadline_hit"))
    reasons = []
    if serious:
        rules = sorted({f["rule"] for f in serious})
        reasons.append("%d serious finding(s): %s" % (len(serious), ", ".join(map(clean_name, rules[:4]))))
    if has_gap:
        reasons.append("%d part(s) not scanned; an incomplete scan is not a pass" % (len(gaps) or 1))
    if cred:
        reasons.append("%d credential-shaped string(s): a note for install, ingest still stops" % len(cred))
    if other:
        reasons.append("%d other unsafe-code note(s)" % len(other))
    if vuln_rt:
        reasons.append("%d runtime pin(s) with known advisories" % vuln_rt)
    st = adv.get("status")
    if adv.get("requested") and st and st != "ok":
        reasons.append(adv.get("reason") or "advisory lookup did not run (%s); not a pass for "
                       "dependencies" % st)
    return {"verdict": verdict, "timeout": timed_out, "ingest_exit": code,
            "counts": {"serious": len(serious), "credential": len(cred), "other": len(other),
                       "vulnerable_runtime": vuln_rt, "vulnerable_other": vuln_other,
                       "incomplete": n_gaps, "timeout": len(tmo), "files": report["files"],
                       "units": len(report["units"])},
            "reasons": reasons[:5]}


def score_lines(report):
    sc = report["score"]
    c = sc["counts"]
    shown = sc["verdict"]
    if shown == "INCOMPLETE" and sc["timeout"] and not c["incomplete"]:
        shown = "TIMEOUT"                    # every gap was time: the S2 label, the same not-a-pass
    lines = ["SCORE: %s -- %s: %d serious, %d credential, %d other code, %d runtime advisories; "
             "%d gaps; %d files, %d units" % (
                 shown, INGEST_WORDS[sc["ingest_exit"]], c["serious"], c["credential"],
                 c["other"], c["vulnerable_runtime"], c["incomplete"] + c["timeout"], c["files"],
                 c["units"])]
    if sc["timeout"]:
        secs = report.get("deadline") if report.get("deadline") is not None else SECRETS_TIMEOUT
        lines.append("TIMEOUT: stopped after %g s; the rest was not seen" % secs)
    return lines


def print_text(report, code):
    for line in score_lines(report):
        print(line)
    print("gt-intake-scan: %s (unit depth %d)" % (clean_name(report["root"], 300),
                                                   report["unit_depth"]))
    for u in report["units"]:
        label = "(root files)" if u["unit"] == "." else ""
        counts = {}
        for f in u["findings"]:
            counts[f["kind"]] = counts.get(f["kind"], 0) + 1
        detail = ", ".join("%s %d" % (k, counts[k]) for k in KINDS if k in counts)
        print("UNIT %s %s %s  %d file(s)%s" % (clean_name(u["unit"]), label, u["status"].upper(),
                                               u["files"], ("  " + detail) if detail else ""))
        n_inc = len(u["incomplete"])
        print("  counts: %d file(s), %d text scanned, %d binary, %d finding(s), %d not scanned "
              "(%d timeout, %d other)" % (u["files"], u.get("scanned", 0), u["binary"],
                                          len(u["findings"]), n_inc, u.get("timeout", 0),
                                          n_inc - u.get("timeout", 0)))
        # code findings first, credentials after (a credential is the lowest tier on the page)
        for f in sorted(u["findings"], key=lambda f: f["kind"] == "credential")[:50]:
            print("  %-16s %s:%d  %s" % (f["kind"], f["file"], f["line"], f["rule"]))
        if len(u["findings"]) > 50:
            print("  ... %d more (use --json)" % (len(u["findings"]) - 50))
        for why in u["incomplete"][:10]:
            print("  not scanned: %s" % why)
        if len(u["incomplete"]) > 10:
            print("  ... %d more not scanned (use --json)" % (len(u["incomplete"]) - 10))
    for line in advisory_lines(report):
        print(line)
    if report["skipped_dirs"]:
        print("skipped (not scanned -- do not read these for ingest): %s"
              % ", ".join(report["skipped_dirs"]))
    print(verdict_line(report, code))


def build_parser():
    ap = argparse.ArgumentParser(
        prog="gt_intake_scan.py",
        description="Scan material for credentials, unsafe code and prompt injection before "
                    "anything reads it for ingest. Read-only; never prints matched text.")
    ap.add_argument("path", help="the directory (or file) about to be ingested")
    ap.add_argument("--unit", metavar="U",
                    help="scan only this unit: a top-level folder name, or '.' for the "
                         "root-level files")
    ap.add_argument("--unit-depth", type=int, default=1, metavar="N",
                    help="folder levels that make a unit (default 1: each top-level folder; "
                         "2 splits a monorepo's packages/<name>)")
    ap.add_argument("--vault", help="the vault whose secrets packs the credential scan uses "
                                    "(default: GT_VAULT, then vault-config.json)")
    ap.add_argument("--deadline", type=float, metavar="SECONDS",
                    help="overall wall-clock budget for the whole scan. When it runs out the "
                         "scan stops and reports INCOMPLETE (exit 3), never clean; the "
                         "credential scan gets only the time left (default: no budget; the "
                         "credential scan alone is capped at %d s)" % SECRETS_TIMEOUT)
    ap.add_argument("--cve-lookup", action="store_true",
                    help="also ask api.osv.dev about pinned dependency versions. Needs the setting "
                         "intake_cve_lookup on (set by you at a terminal), a lockdown level above strict, "
                         "and your real config; otherwise it says so and calls nothing. Sends package "
                         "name, ecosystem and version only; never changes an exit code")
    ap.add_argument("--json", action="store_true", help="the full report as JSON")
    return ap


def main(argv=None):
    ap = build_parser()
    a = ap.parse_args(argv)
    if not os.path.exists(a.path):
        print("gt_intake_scan: %s does not exist" % clean_name(a.path, 300), file=sys.stderr)
        return USAGE
    if a.unit_depth < 1:
        print("gt_intake_scan: --unit-depth must be 1 or more", file=sys.stderr)
        return USAGE
    if a.deadline is not None and not a.deadline > 0:
        print("gt_intake_scan: --deadline must be a positive number of seconds", file=sys.stderr)
        return USAGE
    unit = a.unit.strip("/") if a.unit and a.unit != "." else a.unit
    report = scan(a.path, unit, a.unit_depth, a.vault, a.deadline, a.cve_lookup)
    code = exit_code(report)
    disclosure = (report.get("advisories") or {}).get("disclosure")
    if disclosure:
        print(disclosure, file=sys.stderr)           # stderr, so --json stays a clean document
    report["exit"] = code
    report["verdict"] = verdict_line(report, code)
    if a.json:
        print(json.dumps(report, indent=2))
    else:
        print_text(report, code)
    return code


if __name__ == "__main__":
    sys.exit(main())
