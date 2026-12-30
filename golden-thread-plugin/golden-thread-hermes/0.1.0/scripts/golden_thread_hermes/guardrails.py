"""A Hermes plugin: register(ctx) adds one pre_tool_call guard holding two of gt's own rules.

UNTESTED against a real Hermes host. The hook name and the {"block": True, "reason": ...} answer
follow the host contract the original contribution targeted; the tests use a stand-in.

A SPEED BUMP, NOT A BOUNDARY. It matches text with regular expressions; it does not parse or run a
shell. It stops the plain, common spellings of a few machine-wrecking commands and of credentials
pasted into tool arguments. Anything indirect gets through: a variable holding the target
(`H=~; rm -rf $H`), command substitution (`rm -rf $(echo ~)`), ANSI-C quoting (`$'r\\x6dm'`),
look-alike Unicode, a script written to a file and run later, an encoding other than base64, a
reversed or otherwise transformed credential. docs/README.md lists these. The real boundaries are
the host's own sandbox and permissions, and gt's write broker for the vault.

  * Destructive shell, checked in arguments of tools whose name looks like a shell or code runner
    (any of shell, bash, zsh, sh, terminal, exec, execute, python, py, command, cmd, run, code,
    script, subprocess as a word of the tool name): a recursive rm of /, a home folder (~, ~user,
    $HOME, "$HOME"/, /Users/<name>, /home/<name>) or its contents or parent (~/*, ~/*/, ~/.*, ~/..),
    with rm reached as /bin/rm, \\rm or inside quotes; find on those folders with -delete or
    -exec rm; python's shutil.rmtree of them, or of a variable when the same code names HOME,
    expanduser, Path.home() or assigns "/" or "~" to something; a recursive rm built by string
    concatenation or interpolation in code that names one of those; base64 decoded into a shell;
    making or erasing a file system (mkfs, newfs, wipefs, diskutil erase*/secureErase/zeroDisk/
    randomDisk/partitionDisk); writing raw to a device by redirect (> >> >|), dd of=, tee (any
    option) or the destination of cp, mv, install, rsync (paths normalised first; /dev/null,
    /dev/stdout, /dev/stderr, /dev/tty, /dev/zero, /dev/random, /dev/urandom and /dev/fd/N pass);
    shutdown, reboot, halt, poweroff, init or telinit 0/6 as the command word; systemctl or
    loginctl poweroff/reboot/halt/kexec; launchctl reboot; osascript telling System Events, Finder
    or loginwindow to shut down or restart (by name or raw AppleEvent); systemctl start/isolate of
    poweroff, reboot, halt or kexec .target; cp/mv/install/rsync -t a device; rg --pre and ag/ack
    --pager (they run a command); a fork bomb. The ONE exemption: a line whose COMMAND WORD is
    echo, printf, grep, egrep, fgrep, pytest or python -m pytest, that is a single segment with no
    pipe, list, substitution or process substitution, and whose redirects (if any) go only to
    /dev/null or a plain relative name, is text being shown or filed, not run
    (`echo 'rm -rf /' >> notes.md`). Everything else, including `echo 'rm -rf ~' | anything`, a
    redirect to ~, $HOME, a quoted or escaped path, an absolute path or a hidden or start-up file,
    is checked as a command. A list- or dict-form argument is joined with spaces and checked as one command too.
  * No secret value in any tool's arguments (Core rule: no secrets in the transcript): every string,
    every dictionary key, `key=value` for each pair, and all strings concatenated (a credential split
    across two arguments) are checked against gt's gt_secret_shapes when gt is installed, else a
    short built-in list, in overlapping 256-character windows (so the cost grows with the length, not
    with its square). A refusal names the shape, never the value. Only an EXACT placeholder phrase
    passes (sk-REPLACE-ME, CHANGE_ME, your-api-key-here, <your token>, REDACTED); anything longer, or
    with a digit in it, is a value. An angle-bracket form is letters only, one short word or a few
    words joined by space, - or _, so a real token in <...> is still refused.

  * LIMITS BLOCK, they never skip. A call the guard cannot read is blocked, never passed: a dict or
    list nested deeper than 50 levels (or a cycle), more than 5000 values, more than 100000 characters
    of string in one call, a value of a type it cannot read, or commands nested in more than 4 shells
    is blocked with a reason ("could not check this call"; the reason says to split the write), and so
    is ANY exception raised while checking (RecursionError, MemoryError, anything): pre_tool_call
    returns a block and lets no exception out. Nothing else is capped: every $(..), backtick and <(..)
    in a command is checked, the whole call is put together for the credential-split-across-arguments
    check (at every seam), and whitespace is collapsed before the fork-bomb check. bytes, bytearray and
    memoryview arguments are read as latin-1 text.
  * Text a shell will run is checked as a command: what is inside $(..), backticks and <(..); the text
    after bash -c / sh -c / eval / source; and what an echo, printf or cat inside a substitution prints
    when a shell is fed from it (bash <(echo reboot)). The command text is checked as written and again
    with every quote and backslash taken out (re''boot, r\\m). A POWER COMMAND is decided by token
    presence, not by parsing: in the normalised text (quotes and backslashes removed; $ ( ) { } ; & | <
    > # = , and backticks made spaces; \\NNN, \\xNN and $'..' escapes decoded) any token that is
    reboot, poweroff, halt, shutdown, kexec, soft-reboot, such a .target, or init/telinit followed by 0
    or 6 blocks, nested, wrapped, after any option or fed to a shell. Exempt: `man` alone, and one plain
    echo/printf/cat/grep/pytest segment. A command word that is a variable ("$x" -rf /) cannot be read
    and blocks as "could not check this call". Known false positives are listed in docs/README.md.
"""
import itertools
import os
import posixpath
import re

from . import corelink

SHELL_WORDS = frozenset(("shell", "bash", "zsh", "sh", "terminal", "exec", "execute", "python", "py",
                         "command", "cmd", "run", "code", "script", "subprocess"))
SAFE_DEVICES = frozenset(("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty", "/dev/zero",
                          "/dev/random", "/dev/urandom"))
QUOTES = "'\"`"
TARGET_STRIP = "'\"`();{}"
_TAIL = r"(?:/(?:\*|\.\*|\.\.)?)*"                    # "", /, /*, /*/, /.*, /.., /../..
WIPE_TARGET = re.compile(r"^(?:(?:/(?:\*|\.\*|\.\.)?)+|(?:~[A-Za-z0-9._-]*|\$HOME|\$\{HOME\})" + _TAIL
                         + r"|/(?:Users|home|root)" + _TAIL + r"|/(?:Users|home)/[^/\s]+" + _TAIL + r")$")
SEGMENT_SPLIT = re.compile(r"&&|\|\||[;|&\n]")
RM = re.compile(r"(?:^|[\s/'\"`(\\])rm['\"]?\s+(.*)$")
FIND = re.compile(r"(?:^|[\s/'\"`(\\])find\s+(\S+)")
FIND_KILL = re.compile(r"\s-delete\b|\s-exec\s+(?:\S*/)?rm\b")
DEVICE = re.compile(r"(?:>\|?\s*|\bof=|\btee\s+(?:-\w+\s+)*)(/dev/[^\s'\";|&)]+)")
COPIERS = frozenset(("cp", "mv", "install", "rsync"))
POWER_VERBS = frozenset(("poweroff", "reboot", "halt", "kexec"))
# Commands that only show or search text. NOT rg, ag or ack: --pre and --pager run a command.
PRINTERS = frozenset(("echo", "printf", "cat", "grep", "egrep", "fgrep", "pytest"))
REDIRECT_TARGET = re.compile(r">>?[!|&]?\s*(\S+)")
# The only redirect targets a plain text line may have: /dev/null, or a relative name made of
# letters, digits and `_.-@+` parts (no `~`, `$`, quote, backslash, `..` or dot-prefixed part).
PLAIN_TARGET = re.compile(r"^(?:/dev/null|[A-Za-z0-9_][\w.@+-]*(?:/[A-Za-z0-9_][\w.@+-]*)*)$")
# A file that a shell, cron or the system reads back later: text sent there is persisted to run.
STARTUP_FILE = re.compile(r"cron|profile|rc\.local|LaunchAgents|LaunchDaemons|\brc$|^bin/|/bin/", re.I)
POWER_TARGETS = frozenset(("poweroff", "reboot", "halt", "kexec"))
OSA_POWER = re.compile(r"\b(?:shut\s*down|restart)\b|aevt(?:rsdn|rest)", re.I)
OSA_APPS = re.compile(r"System Events|Finder|loginwindow", re.I)
# Text that makes a variable, or a string built from one, plausibly a home folder or `/`.
HOMEISH = re.compile(r"\bHOME\b|expanduser|Path\.home\(\)|pw_dir|getpwuid|=\s*[\"']/[\"']|=\s*[\"']~"
                     r"|=\s*[\"']/(?:Users|home|root)\b")
# The right-hand side of an assignment that makes a variable a home folder or `/`.
HOME_VALUE = re.compile(r"\bHOME\b|expanduser|\.home\(\)|pw_dir|getpwuid|[\"']~|[\"']/[\"']"
                        r"|[\"']/(?:Users|home|root)(?:[\"'/]|$)")
RMTREE_VAR = re.compile(r"rmtree\s*\(\s*(?:path\s*=\s*)?(?:(?:str|Path|pathlib\.Path)\(\s*)?([A-Za-z_]\w*)\s*[,)]")
RM_LIST = re.compile(r"\[\s*[\"'](?:\S*/)?rm[\"']\s*,((?:\s*[\"']-[\w-]+[\"']\s*,)+)")
RM_BUILT = re.compile(r"\brm\s+((?:(?:-\w+|--[\w-]+)\s+)+)(?:['\"]\s*\+|\{|%[sd(]|\$\{)")
FORK_ANCHOR = re.compile(r"\(\s*\)\s*\{\s*([\w:]+)")   # name(){ name ...: the name after the brace
SUBSTITUTION = re.compile(r"\$\(([^()]*)\)|`([^`]*)`|[<>]\(([^()]*)\)")
SHELLS = frozenset(("sh", "bash", "zsh", "dash", "ksh", "csh", "tcsh", "fish", "eval", "source", "."))
SHELL_C = re.compile(r"^-\w*c\w*$")
PAYLOAD_PRINTERS = re.compile(r"^\s*(?:\S*/)?(?:echo|printf|cat)\s+(?:-\w+\s+)*")
# Words that run the next command. A power command anywhere after one of these is run.
WRAPPERS = frozenset(("sudo", "env", "nohup", "exec", "command", "nice", "time", "doas", "timeout", "busybox", "setsid",
                      "stdbuf", "runuser", "chroot", "ssh", "watch", "caffeinate", "ionice", "chrt", "taskset", "xargs",
                      "su", "unbuffer", "pkexec", "flock", "nsenter", "strace", "systemd-run", "at", "script"))
POWER_ARGS = frozenset(("poweroff", "reboot", "halt", "kexec", "soft-reboot"))

# Limits. A guard that cannot read an argument must not pass it, and must not take unbounded time.
MAX_DEPTH = 50             # nesting of dicts and lists
MAX_NODES = 5000           # values and containers in one call
MAX_CHARS = 100000         # characters of string in one call
SCAN_WINDOW = 256          # secret shapes are looked for window by window (a quadratic scan on a long run)
SCAN_STEP = 160            # ... each window starts 160 after the last: 96 characters overlap
MAX_SHELL_DEPTH = 4        # shells inside shells (bash -c 'bash -c ...'): deeper than this is blocked
BASE64_SHELL = re.compile(r"\bbase64\s+(?:-\w*[dD]\w*|--decode)\b[^|]*\|\s*(?:sudo\s+)?\S*\b(?:ba|z|da|k)?sh\b")
RMTREE = re.compile(r"rmtree\s*\(\s*(?:path\s*=\s*)?(?:[\"']\s*(?:/|~[^\"'/]*|/Users/[^\"'/]+|/home/[^\"'/]+|/root)/?\s*[\"']"
                    r"|(?:os\.path\.)?expanduser\(\s*[\"']~|(?:pathlib\.)?Path\.home\(\)|os\.environ\[)")
MKFS = re.compile(r"(?:^|[\s/])(?:mkfs(?:\.\w+)?|newfs(?:_\w+)?|wipefs)\b"
                  r"|\bdiskutil\s+(?:erase\w*|secureErase|zeroDisk|randomDisk|partitionDisk)\b")
POWER = frozenset(("shutdown", "reboot", "halt", "poweroff"))
PREFIX_WORDS = frozenset(("sudo", "env", "nohup", "exec", "command", "nice", "time", "doas"))

FALLBACK_SHAPES = [
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}")),
    ("GitHub fine-grained token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}")),
    ("Anthropic API key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("AWS access key id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[abprse]-[A-Za-z0-9-]{12,}")),
    ("private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
]


def _wipe_target(word):
    t = word.strip(TARGET_STRIP)
    for q in QUOTES:
        t = t.replace(q, "")
    return bool(t) and bool(WIPE_TARGET.match(t))


def _rm_is_destructive(rest):
    recursive, targets, opts_done = False, [], False
    for w in rest.split():
        bare = w.strip(TARGET_STRIP)
        if not opts_done and bare == "--":
            opts_done = True
        elif not opts_done and bare.startswith("--"):
            recursive = recursive or bare == "--recursive"
        elif not opts_done and bare.startswith("-") and len(bare) > 1:
            recursive = recursive or "r" in bare or "R" in bare
        else:
            targets.append(w)
    return recursive and any(_wipe_target(t) for t in targets)


def _unsafe_device(word):
    """True for a /dev/ path that is not one of the harmless pseudo-devices."""
    norm = posixpath.normpath(word.strip(TARGET_STRIP))
    return (norm.startswith("/dev/") and norm not in SAFE_DEVICES
            and not re.match(r"^/dev/fd/\d+$", norm))


def _target_dirs(words):
    """The values of -t DIR and --target-directory[=]DIR in `words`."""
    for i, w in enumerate(words):
        if w in ("-t", "--target-directory") and i + 1 < len(words):
            yield words[i + 1]
        elif w.startswith("--target-directory="):
            yield w.split("=", 1)[1]


def _prints_only(seg, word, rest, n_segments):
    """True for ONE plain segment that only shows or files text (echo 'rm -rf /' >> notes.md,
    grep 'rm -rf /' README.md, pytest -k 'rm -rf /'). Anything else is checked as a command: a
    pipeline or list (text fed on to something), a substitution or process substitution
    ($(..), backticks, <(..), >(..)), or a redirect to anything but /dev/null or a plain relative
    name. The decision is made on the COMMAND WORD (`pytest=1 rm -rf ~` has the word rm)."""
    pytest_module = word.startswith("python") and rest[:2] == ["-m", "pytest"]
    if n_segments != 1 or not (word in PRINTERS or pytest_module):
        return False
    if re.search(r"\$\(|`|[<>]\(", seg):
        return False
    return all(PLAIN_TARGET.match(t) and not STARTUP_FILE.search(t) for t in REDIRECT_TARGET.findall(seg))


def _command_word(seg):
    words = [w.strip(QUOTES + "\\") for w in seg.split()]
    i = 0
    while i < len(words):
        w = words[i]
        if w in PREFIX_WORDS or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w) or (i and w.startswith("-")):
            i += 1
            continue
        return posixpath.basename(w), words[i + 1:]
    return "", []


def _skip_space(t, i):
    return i + 1 if t[i:i + 1] == " " else i


def _expect(t, i, text):
    return i + len(text) if t.startswith(text, i) else -1


def _fork_bomb(command):
    """name(){ name|name& };name, with any whitespace. The whitespace is collapsed first and the name
    is the word after the brace, so the check is linear and no padding hides it."""
    t = re.sub(r"\s+", " ", command)
    for a in FORK_ANCHOR.finditer(t):
        name = a.group(1)
        if not t[max(0, a.start() - len(name) - 1):a.start()].rstrip().endswith(name):
            continue
        i = _skip_space(t, a.end())
        for part in ("|", None, "&?", "}", ";", None):
            if part is None:
                i = _expect(t, _skip_space(t, i), name)
            elif part == "&?":
                i = _skip_space(t, i)
                i = i + 1 if t[i:i + 1] == "&" else i
            else:
                i = _expect(t, _skip_space(t, i), part)
            if i < 0:
                break
        else:
            return True
    return False


OCTAL = re.compile(r"\\0?([0-7]{3})")
HEX = re.compile(r"\\x([0-9A-Fa-f]{2})")
ANSI_C = re.compile(r"\$'((?:[^'\\]|\\.)*)'")
ANSI_ESC = re.compile(r"\\(x[0-9A-Fa-f]{1,2}|[0-7]{1,3}|u[0-9A-Fa-f]{4}|.)", re.S)
SIMPLE_ESC = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "e": "\x1b", "f": "\f", "v": "\v"}
POWER_TOKENS = frozenset(("reboot", "poweroff", "halt", "shutdown", "kexec", "soft-reboot"))
TOKEN_SEPARATORS = re.compile(r"[$(){}\[\];&|<>#=,]")


def _ansi_c(body):
    def one(m):
        g = m.group(1)
        if g[0] == "x":
            return chr(int(g[1:], 16))
        if g[0] == "u":
            return chr(int(g[1:], 16))
        if g[0] in "01234567":
            return chr(int(g, 8) % 256)
        return SIMPLE_ESC.get(g, g)
    return ANSI_ESC.sub(one, body)


def _decode(text):
    """$'..' ANSI-C quoting and simple \\NNN octal and \\xNN escapes (printf '\\162eboot'), decoded."""
    text = ANSI_C.sub(lambda m: _ansi_c(m.group(1)), text)
    text = OCTAL.sub(lambda m: chr(int(m.group(1), 8) % 256), text)
    return HEX.sub(lambda m: chr(int(m.group(1), 16)), text)


def _power_tokens(text):
    """True when the normalised text holds a power word as a token, wherever it sits: no parsing, so
    no nesting, wrapper, option or encoding hides it. Quotes and backslashes are removed (re''boot),
    $ ( ) { } ; & | < > # = , and backticks become spaces, simple escapes are decoded first. A power
    word is reboot, poweroff, halt, shutdown, kexec, soft-reboot, a power .target, or init/telinit
    followed by 0 or 6."""
    t = TOKEN_SEPARATORS.sub(" ", re.sub(r"[\"'\\]", "", _decode(text)).replace("`", " "))
    toks = [posixpath.basename(w.rstrip("/")) for w in t.split()]
    for i, w in enumerate(toks):
        if w in POWER_TOKENS or (w.endswith(".target") and w[:-7] in POWER_TOKENS):
            return True
        if w in ("init", "telinit") and toks[i + 1:i + 2] in (["0"], ["6"]):
            return True
    return False


def _power_exempt(seg, word, rest, n_segments):
    """The two exact exemptions from the power-word check: `man` alone on a plain line, and one plain
    echo/printf/cat/grep/pytest segment (see _prints_only)."""
    if n_segments == 1 and word == "man" and not re.search(r"\$\(|`|[<>]\(", seg):
        return True
    return _prints_only(seg, word, rest, n_segments)


def _variable_command(word):
    """A command word that is a variable ($x, "$x", ${CC}): what it runs cannot be read. A path that
    starts with a variable ($HOME/bin/tool) and $(..) / $'..' are not this."""
    return (word.startswith("$") and not word.startswith(("$(", "$'"))
            and not re.match(r"^\$\{?[A-Za-z_]\w*\}?/", word))


def _unquote(text):
    return text.replace("'", "").replace('"', "").replace("\\", "")


def _payload(text):
    """The program text a shell would run from `text`: what an echo/printf/cat prints, escapes
    decoded, quotes off."""
    return _unquote(_decode(PAYLOAD_PRINTERS.sub("", text, count=1)))


def destructive(command):
    """-> a reason string when `command` matches one of the wrecking spellings above, else None.
    The text is checked as written and again with every quote and backslash taken out, so a word
    split by quotes (re''boot, r\\m) is the word it will be."""
    why = _destructive(command, 0)
    if why:
        return why
    plain = _unquote(_decode(command))
    return _destructive(plain, 0) if plain != command else None


def _destructive(command, depth):
    command = command.replace(">|", ">").replace(">&", ">")     # a clobbering or merging redirect, not a pipe
    if _fork_bomb(command):
        return "a fork bomb"
    if BASE64_SHELL.search(command):
        return "base64-decoded text run by a shell"
    if RMTREE.search(command):
        return "a recursive delete of the root or a home folder"
    names = {m.group(1) for m in RMTREE_VAR.finditer(command)}
    if names:
        for a in re.finditer(r"\b([A-Za-z_]\w*)\s*=(?!=)\s*([^;\n]*)", command):
            if a.group(1) in names and HOME_VALUE.search(a.group(2)):
                return "a recursive delete of a variable set from the root or a home folder"
    if HOMEISH.search(command):
        m = RM_BUILT.search(command) or RM_LIST.search(command)
        if m and re.search(r"-\w*[rR]|--recursive", m.group(1)):
            return "a recursive remove of a path built from the root or a home folder"
    segs = [seg.strip() for seg in SEGMENT_SPLIT.split(command) if seg.strip()]
    outer = len(segs)
    # What a $(..), backtick or <(..) holds is a command of its own.
    inners = []
    for sub_ in SUBSTITUTION.finditer(command):
        inner = next(g for g in sub_.groups() if g is not None)
        inners.append(inner)
        segs += [seg.strip() for seg in SEGMENT_SPLIT.split(inner) if seg.strip()]
    words = [_command_word(seg) for seg in segs]
    fed = any(w in SHELLS for w, _ in words[:outer]) or any(g.startswith(("$(", "`")) for g in segs[:outer])
    for n, (seg, (word, rest)) in enumerate(zip(segs, words)):
        if not _prints_only(seg, word, rest, len(segs)):
            m = RM.search(seg)
            if m and _rm_is_destructive(m.group(1)):
                return "a recursive remove of the root or a home folder"
            m = FIND.search(seg)
            if m and FIND_KILL.search(seg) and _wipe_target(m.group(1)):
                return "a find that deletes from the root or a home folder"
            if MKFS.search(seg):
                return "making or erasing a file system"
        if not _power_exempt(seg, word, rest, len(segs)) and _power_tokens(seg):
            return "shutting down or restarting the machine"
        if n < outer and _variable_command(word):
            raise _Unreadable("use a variable as the command word, which the guard cannot read")
        if word in ("rg", "ag", "ack") and any(w in ("--pre", "--pager") or w.startswith(("--pre=", "--pager="))
                                               for w in rest):
            return "a search tool told to run another command"
        if word == "osascript" and OSA_POWER.search(seg) and OSA_APPS.search(seg):
            return "shutting down or restarting the machine"
        args = [w for w in rest if not w.startswith("-")]
        if "#" in " ".join(args):                        # a trailing comment is not an argument
            args = list(itertools.takewhile(lambda w: not w.startswith("#"), args))
        if word in COPIERS and args and _unsafe_device(args[-1]):
            return "writing raw to a device"
        if word in COPIERS and any(_unsafe_device(t) for t in _target_dirs(rest)):
            return "writing raw to a device"
        if word == "tee" and any(_unsafe_device(a) for a in args):
            return "writing raw to a device"
        if any(_unsafe_device(dev) for dev in DEVICE.findall(seg)):
            return "writing raw to a device"
        # A shell is handed text to run: bash -c 'TEXT', eval TEXT, source <(echo TEXT), sh -c "$(echo TEXT)".
        if word in SHELLS and (word in ("eval", "source", ".") or any(SHELL_C.match(w) for w in rest)):
            c = next((k for k, w in enumerate(rest) if SHELL_C.match(w)), -1)
            text = " ".join(rest[c + 1:] if word not in ("eval", "source", ".") else rest)
            why = _run_text(text, depth)
            if why:
                return why
    if fed:
        for inner in inners:
            why = _run_text(inner, depth, printed=True)
            if why:
                return why
    return None


def _run_text(text, depth, printed=False):
    """Check `text` as a command line that is about to be run, one shell level down. `printed`:
    the text is what a command inside $(..) or <(..) prints, so an echo/printf/cat in front of it is
    not part of the program."""
    if not text.strip():
        return None
    if depth >= MAX_SHELL_DEPTH:
        return "a command inside too many nested shells to check"
    return _destructive(_payload(text) if printed else _unquote(text), depth + 1)


def _is_shell_tool(name):
    return bool(set(re.split(r"[^a-z0-9]+", str(name).lower())) & SHELL_WORDS)


def secret_labels(text):
    shapes = corelink.try_load("gt_secret_shapes")
    if shapes is not None:
        try:
            return shapes.secret_findings(text)
        except Exception:                                # noqa: BLE001  fall through to the short list
            pass
    return sorted({name for name, rx in FALLBACK_SHAPES if rx.search(text)})


PLACEHOLDER = re.compile(r"^[\s\"'`]*(?:(?:sk|pk|key|api)[-_])?(?:replace[-_ ]?me|change[-_ ]?me|redacted|placeholder"
                         r"|your(?:[-_ ][a-z]+){1,4}[-_ ]here|<(?:[a-z]{1,12}|[a-z]+(?:[-_ ][a-z]+){1,5})>)[\s\"'`]*$", re.I)


def _placeholder(text):
    """EXACTLY a placeholder phrase (sk-REPLACE-ME, CHANGE_ME, your-api-key-here, <your token>, REDACTED):
    talking about a credential, not holding one. Anything longer, or with a digit, is a value."""
    return isinstance(text, str) and len(text) <= 80 and bool(PLACEHOLDER.match(text))


_KEY = object()             # marks a dictionary key on the walk's stack


class _Unreadable(Exception):
    """The arguments cannot be read within the limits; the message says which, never what they held."""


def _walk(args):
    """-> (values, every, pairs): every string, every string and dictionary key, and `key=value` for
    each string pair. Iterative (no recursion limit to hit) and bounded, and a bound BLOCKS: a dict or
    list nested deeper than MAX_DEPTH (or a cycle), more than MAX_NODES values, more than MAX_CHARS of
    string, or a value of a type the guard cannot read raises _Unreadable. bytes, bytearray and
    memoryview are read as latin-1 text; a path object as its path; sets and tuples as lists."""
    values, every, pairs = [], [], []
    stack = [(args, 0)]
    nodes = chars = 0
    while stack:
        item, depth = stack.pop()
        nodes += 1
        if nodes > MAX_NODES:
            raise _Unreadable("hold more than %d values; split the call into smaller calls" % MAX_NODES)
        if isinstance(item, tuple) and len(item) == 2 and item[0] is _KEY:
            every.append(item[1])
            chars += len(item[1])
        elif item is None or isinstance(item, (bool, int, float)):
            pass
        else:
            if isinstance(item, (bytes, bytearray, memoryview)):
                item = bytes(item).decode("latin-1")
            elif isinstance(item, os.PathLike):
                item = os.fspath(item)
                item = item.decode("latin-1") if isinstance(item, bytes) else item
            if isinstance(item, str):
                values.append(item)
                every.append(item)
                chars += len(item)
            elif isinstance(item, (dict, list, tuple, set, frozenset)):
                if depth >= MAX_DEPTH:
                    raise _Unreadable("are nested deeper than %d levels; flatten them" % MAX_DEPTH)
                if isinstance(item, dict):
                    entries = [(_text(k), v) for k, v in item.items()]
                    for k, v in entries:
                        v = _text(v)
                        if isinstance(k, str) and isinstance(v, str) and not _placeholder(v):
                            pairs.append("%s=%s" % (k[-128:], v[:128]))     # the key and the start of its value
                    for k, v in reversed(entries):
                        stack.append((v, depth + 1))
                        if isinstance(k, str):
                            stack.append(((_KEY, k), depth + 1))
                else:
                    for v in reversed(list(item)):
                        stack.append((v, depth + 1))
            else:
                raise _Unreadable("hold a value of type %s, which the guard cannot read" % type(item).__name__)
        if chars > MAX_CHARS:
            raise _Unreadable("are too large to check (over %d characters); split the write into smaller calls"
                              % MAX_CHARS)
    return values, every, pairs


def _text(x):
    """bytes-like -> latin-1 text; anything else as it was."""
    return bytes(x).decode("latin-1") if isinstance(x, (bytes, bytearray, memoryview)) else x


def _windows(text):
    """`text` itself when short, else overlapping windows: a secret shape is looked for in each, so
    the scan costs the same per character however long the string is."""
    if len(text) <= SCAN_WINDOW:
        yield text
        return
    for i in range(0, len(text), SCAN_STEP):
        yield text[i:i + SCAN_WINDOW]
        if i + SCAN_WINDOW >= len(text):
            return


def _seams(parts):
    """The text of `parts` joined, but only the stretches within SCAN_WINDOW of a joint between two
    parts (merged where they touch). Linear: the stretches never add up to more than the join."""
    spans, pos, end = [], 0, 0
    joined = "".join(parts)
    for part in parts[:-1]:
        pos += len(part)
        lo, hi = max(0, pos - SCAN_WINDOW), min(len(joined), pos + SCAN_WINDOW)
        if spans and lo <= spans[-1][1]:
            spans[-1][1] = hi
        else:
            spans.append([lo, hi])
    return [joined[lo:hi] for lo, hi in spans]


def _credential_labels(values, every, pairs):
    found = set()
    texts = list(every) + pairs
    # a credential split across arguments: the arguments run together, and every place two of them
    # meet is scanned (a match across a seam lies within SCAN_WINDOW of it). The whole call is
    # covered, whatever its length (a call over MAX_CHARS was already blocked, never cut short).
    texts += _seams(every)
    if len(values) != len(every):
        texts += _seams(values)
    for text in texts:
        for w in _windows(text):
            found.update(secret_labels(w))
    return sorted(found)


def _check(tool_name, args):
    args = args if isinstance(args, dict) else {"value": args}
    values, every, pairs = _walk(args)
    if _is_shell_tool(tool_name):
        for t in values + ([" ".join(values)] if len(values) > 1 else []):
            why = destructive(t)
            if why:
                return {"block": True, "reason": "Golden Thread guard: refused %s." % why}
    values = [v for v in values if not _placeholder(v)]
    every = [v for v in every if not _placeholder(v)]
    labels = _credential_labels(values, every, pairs)
    if labels:
        return {"block": True, "reason": "Golden Thread guard: a tool argument holds a credential "
                "(%s). Put secrets in the secret store and pass a reference." % ", ".join(labels)}
    return None


def pre_tool_call(*, tool_name="", args=None, session_id="", **kwargs):
    """-> None to let the call run, or {"block": True, "reason": ...}. Fails closed: arguments that
    cannot be read within the limits, and ANY error while checking them, block the call. No
    exception leaves this function."""
    try:
        return _check(tool_name, args)
    except _Unreadable as e:
        return {"block": True, "reason": "Golden Thread guard: could not check this call: its arguments %s." % e}
    except Exception as e:                                # noqa: BLE001  RecursionError, MemoryError, anything
        return {"block": True, "reason": "Golden Thread guard: could not check this call (%s); "
                "blocked because a call the guard cannot read is not let through." % type(e).__name__}


def register(ctx):
    """The host's plugin entry point."""
    ctx.register_hook("pre_tool_call", pre_tool_call)
