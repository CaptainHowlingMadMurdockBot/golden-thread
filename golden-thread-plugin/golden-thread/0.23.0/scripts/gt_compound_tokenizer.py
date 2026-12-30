"""Compound command tokenizer and canonicalizer.

Splits a command into stages joined by ``;``, ``&&``, ``||`` or ``|`` with
our own single-pass scanner. It never judges safety and runs nothing.
"""

MAX_CHARS = 6000
MAX_STAGES = 8

_LETTERS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
_DIGITS = "0123456789"
_PUNCT = "_./:,@+-=%"
_WORD_CHARS = frozenset(_LETTERS + _DIGITS + _PUNCT)
_DQ_CHARS = frozenset(_LETTERS + _DIGITS + _PUNCT + " ")


class CompoundRefused(Exception):
    def __init__(self, reason, offset=None):
        Exception.__init__(self, reason)
        self.reason = reason
        self.offset = offset

    def __str__(self):
        if self.offset is not None:
            return "%s (at character %d)" % (self.reason, self.offset)
        return str(self.reason)


class Word(str):
    def __new__(cls, text, quoted=False):
        obj = str.__new__(cls, text)
        obj.quoted = bool(quoted)
        return obj


def tokenize(command):
    if not isinstance(command, str):
        raise CompoundRefused("not a string")
    if len(command) > MAX_CHARS:
        raise CompoundRefused("command longer than %d characters" % MAX_CHARS)

    stages = []
    operators = []
    stage = []
    buf = []
    state = {"in_word": False, "quoted": False}

    def flush():
        if state["in_word"]:
            stage.append(Word("".join(buf), quoted=state["quoted"]))
        del buf[:]
        state["in_word"] = False
        state["quoted"] = False

    def end_stage(op):
        flush()
        if not stage:
            raise CompoundRefused("empty stage")
        stages.append(list(stage))
        del stage[:]
        if len(stages) > MAX_STAGES:
            raise CompoundRefused(
                "too many stages (%d, limit %d)" % (len(stages), MAX_STAGES)
            )
        if op is not None:
            operators.append(op)

    n = len(command)
    i = 0
    while i < n:
        c = command[i]
        if c == "'":
            j = command.find("'", i + 1)
            if j == -1:
                raise CompoundRefused("unclosed quote", i)
            for k in range(i + 1, j):
                if command[k] in ("\x00", "\r", "\n"):
                    raise CompoundRefused(
                        "character not allowed in single quotes: %r" % command[k], k
                    )
            buf.append(command[i + 1:j])
            state["in_word"] = True
            state["quoted"] = True
            i = j + 1
        elif c == '"':
            j = i + 1
            while j < n and command[j] != '"':
                if command[j] not in _DQ_CHARS:
                    raise CompoundRefused(
                        "character not allowed in double quotes: %r" % command[j], j
                    )
                j += 1
            if j >= n:
                raise CompoundRefused("unclosed quote", i)
            buf.append(command[i + 1:j])
            state["in_word"] = True
            state["quoted"] = True
            i = j + 1
        elif c == " ":
            flush()
            i += 1
        elif c == ";":
            end_stage(";")
            i += 1
        elif c == "&":
            if i + 1 < n and command[i + 1] == "&":
                end_stage("&&")
                i += 2
            else:
                raise CompoundRefused(
                    "character not allowed outside quotes: %r" % c, i
                )
        elif c == "|":
            if i + 1 < n and command[i + 1] == "|":
                end_stage("||")
                i += 2
            else:
                end_stage("|")
                i += 1
        elif c in _WORD_CHARS:
            buf.append(c)
            state["in_word"] = True
            i += 1
        else:
            raise CompoundRefused(
                "character not allowed outside quotes: %r" % c, i
            )

    end_stage(None)
    return stages, operators


_SUPPORTED = ("cat", "head", "tail", "wc", "ls", "grep", "echo", "pwd",
              "sort", "uniq", "cut")


def _is_quoted(w):
    return bool(getattr(w, "quoted", False))


def _is_option(w):
    return len(w) > 1 and w.startswith("-") and not _is_quoted(w)


def _split_plain(words):
    """Return (options, operands) for generic commands."""
    options = []
    i = 0
    while i < len(words) and _is_option(words[i]):
        if words[i] == "--":
            i += 1
            break
        options.append(str(words[i]))
        i += 1
    return options, [str(w) for w in words[i:]]


def canonicalize(argv):
    if not argv:
        raise CompoundRefused("unsupported command: ")
    name = str(argv[0])
    if name not in _SUPPORTED:
        raise CompoundRefused("unsupported command: %s" % name)
    words = list(argv[1:])

    if name in ("cat", "wc", "ls"):
        options, operands = _split_plain(words)
        out = [name] + options
        if operands:
            out.append("--")
            out.extend(operands)
        return out

    if name in ("head", "tail"):
        options = []
        i = 0
        while i < len(words) and _is_option(words[i]):
            w = str(words[i])
            if w == "--":
                i += 1
                break
            body = w[1:]
            if body and all(ch in _DIGITS for ch in body):
                options.extend(["-n", body])
                i += 1
            elif w in ("-n", "-c"):
                if i + 1 >= len(words):
                    raise CompoundRefused("option %s needs a count" % w)
                options.extend([w, str(words[i + 1])])
                i += 2
            else:
                raise CompoundRefused("option not allowed for %s: %r" % (name, w))
        operands = [str(w) for w in words[i:]]
        out = [name] + options
        if operands:
            out.append("--")
            out.extend(operands)
        return out

    if name == "grep":
        options = []
        i = 0
        while i < len(words) and _is_option(words[i]):
            w = str(words[i])
            if w == "--":
                i += 1
                break
            if w in ("-e", "-f", "-r"):
                raise CompoundRefused("grep option not allowed: %s" % w)
            options.append(w)
            i += 1
        operands = words[i:]
        if len(operands) != 1:
            raise CompoundRefused("grep takes exactly one pattern")
        pat = operands[0]
        if pat.startswith("-") and not _is_quoted(pat):
            raise CompoundRefused("grep pattern starting with '-' must be quoted")
        return ["grep"] + options + ["-e", str(pat)]

    if name == "echo":
        for w in words:
            if w.startswith("-"):
                raise CompoundRefused("echo word must not start with '-'")
        return [name] + [str(w) for w in words]

    if name == "pwd":
        if words:
            raise CompoundRefused("pwd takes no arguments")
        return ["pwd"]

    return [name] + [str(w) for w in words]
