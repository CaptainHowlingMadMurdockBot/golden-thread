#!/usr/bin/env python3
"""Preflight checks for a DART job.

``problems(job, *, step, gate, hidden_dir="")`` returns *every* reason the job
could not run, as a list of one line messages.  An empty list means the job is
ready to go.

The module is deliberately inert: standard library only, no model, no network
and nothing is ever written to disk.
"""

from __future__ import annotations

import ast
import io
import numbers
import os
import re
import stat
import subprocess
import tokenize

__all__ = ["problems"]

#: name of the plugin folder inside the work tree
PLUGIN_DIR = "golden-thread-plugin"

#: importing one of these means the test needs the network sandbox
NET_MODULES = frozenset(("socket", "socketserver", "http.server"))

#: largest source file the shared reader will return
SOURCE_MAX_BYTES = 400000


def _one_line(text):
    """Collapse *text* into a single line."""
    return " ".join(str(text).split())


def _could_not(what, exc):
    """The message used when a check itself blows up."""
    if isinstance(exc, str):
        return "could not check {0}: {1}".format(what, exc)
    return "could not check {0} ({1})".format(what, type(exc).__name__)


def _read_source(path):
    """Read one bounded source file.

    Return ``("ok", text, physical_line_count)``, ``("missing",)`` or
    ``("error", reason)``.
    """
    try:
        metadata = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return ("missing",)
    except (OSError, ValueError) as exc:
        return ("error", type(exc).__name__)

    if not stat.S_ISREG(metadata.st_mode):
        return ("missing",)

    try:
        with open(path, "rb") as handle:
            raw = handle.read(SOURCE_MAX_BYTES + 1)
        if len(raw) > SOURCE_MAX_BYTES:
            return ("error", "file is larger than {0} bytes".format(SOURCE_MAX_BYTES))
        encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
        text = raw.decode(encoding)
    except (OSError, ValueError, SyntaxError, LookupError, UnicodeError) as exc:
        return ("error", type(exc).__name__)

    line_count = text.count("\n") + text.count("\r") - text.count("\r\n")
    if text and not (text.endswith("\n") or text.endswith("\r")):
        line_count += 1
    return ("ok", text, line_count)


def _read_scan_text(path):
    """Read one file for the secret scan: bounded, and undecodable bytes are replaced, not refused.

    Unlike ``_read_source`` (strict, for Python source), a file over the bound or one that is not a
    regular file is skipped, and bytes that are not UTF-8 become U+FFFD so the rest is still scanned.
    Return ``("ok", text)`` or ``("skip",)``.
    """
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            return ("skip",)
        with open(path, "rb") as handle:
            raw = handle.read(SOURCE_MAX_BYTES + 1)
    except (FileNotFoundError, NotADirectoryError):
        return ("skip",)
    except (OSError, ValueError) as exc:
        return ("error", type(exc).__name__)
    if len(raw) > SOURCE_MAX_BYTES:
        return ("skip",)
    return ("ok", raw.decode("utf-8", errors="replace"))


def _as_list(value):
    """Best effort conversion of a job field into a list."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    try:
        return list(value)
    except TypeError:
        return []


def _path_problem(kind, path):
    """Return a message when *path* is not a safe relative path, else None."""
    if not isinstance(path, str) or not path.strip():
        return "{0} path {1} is empty".format(kind, path)
    if os.path.isabs(path) or path.startswith("/") or os.path.splitdrive(path)[0]:
        return "{0} path {1} is not relative (absolute path)".format(kind, path)
    if os.path.normpath(path) != path:
        return (
            "{0} path {1} is not normalised (not normalized): "
            "use a plain relative path".format(kind, path)
        )
    flat = path.replace("\\", "/")
    if flat == ".." or flat.startswith("../"):
        return "{0} path {1} escapes the plugin folder (starts with ..)".format(kind, path)
    return None


def _under_tests(path):
    """True when *path* points at the tests folder of the plugin."""
    flat = str(path).replace("\\", "/")
    return flat == "tests" or flat.startswith("tests/")


def _is_test_file(path):
    """True when *path* is a ``tests/test*.py`` file directly in tests/."""
    if not isinstance(path, str) or not path.startswith("tests/"):
        return False
    name = path[len("tests/"):]
    return "/" not in name and name.startswith("test") and name.endswith(".py")


def _base(tree):
    """The folder job paths start from: the tree itself for a flat repo."""
    plugin = os.path.join(tree, PLUGIN_DIR)
    tests = os.path.join(tree, "tests")
    if (
        not os.path.lexists(plugin)
        and os.path.isdir(tests)
        and not os.path.islink(tests)
    ):
        return tree
    return plugin


def _imported_names(line):
    """Yield the dotted module names imported by one logical source line."""
    if line.startswith("import "):
        body = line[len("import "):]
        for part in body.split(","):
            part = part.strip()
            if part:
                yield part.split()[0]
    elif line.startswith("from "):
        body = line[len("from "):]
        marker = body.find(" import")
        if marker == -1:
            module = body.strip().split()[0] if body.strip() else ""
            names = []
        else:
            module = body[:marker].strip()
            names = []
            for part in body[marker + len(" import"):].split(","):
                part = part.strip()
                if part:
                    names.append(part.split()[0])
        if module:
            yield module
        for name in names:
            if name and name != "*":
                yield "{0}.{1}".format(module, name)


def _imports_network(source):
    """True when *source* imports socket, socketserver or http.server."""
    for raw in source.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        for name in _imported_names(line):
            if name in NET_MODULES:
                return True
    return False


def _git_status(tree, relative):
    """Return what ``git status --porcelain`` prints for *relative*."""
    try:
        completed = subprocess.run(
            ["git", "-C", tree, "status", "--porcelain", "--", relative],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except (OSError, ValueError):
        return ""
    return (completed.stdout or b"").decode("utf-8", "replace")


def _test_files(base, hidden_dir, module):
    """The candidate test files of *module* (hidden copy and/or tree copy)."""
    files = []
    if hidden_dir:
        files.append(os.path.join(hidden_dir, module + ".py"))
    files.append(os.path.join(base, "tests", module + ".py"))
    return files


def problems(job, *, step, gate, hidden_dir=""):
    """Return every reason *job* could not run (an empty list means ready)."""
    found = []
    if not isinstance(job, dict):
        job = {}
    tree = job.get("tree") or ""
    if not isinstance(tree, str):
        tree = str(tree)
    base = _base(tree)
    flat_repo = base == tree
    write_tests = job.get("write_tests") is True
    edits = _as_list(job.get("edit"))
    reads = _as_list(job.get("read"))
    tests = _as_list(job.get("tests"))
    wants_net = job.get("test_net") is True

    def add(message):
        found.append(_one_line(message))

    # 1 - the tree must not be refused
    try:
        refusal = step.tree_refused(tree)
        if refusal:
            add(refusal)
    except BaseException as exc:  # a broken check must never stop the others
        add(_could_not("tree_refused", exc))

    # 2 - the farm must be ready
    try:
        refusal = step.farm_ready()
        if refusal:
            add(refusal)
    except BaseException as exc:
        add(_could_not("farm_ready", exc))

    # 3 - every path must be relative, normalised and stay inside the plugin
    good_edits = []
    for path in edits:
        try:
            problem = _path_problem("edit", path)
        except BaseException as exc:
            add(_could_not("edit paths", exc))
            continue
        if problem:
            add(problem)
        else:
            good_edits.append(path)

    good_reads = []
    for path in reads:
        try:
            problem = _path_problem("read", path)
        except BaseException as exc:
            add(_could_not("read paths", exc))
            continue
        if problem:
            add(problem)
        else:
            good_reads.append(path)

    # 4 - an engine may not edit the tests
    for path in good_edits:
        try:
            if write_tests:
                if not _is_test_file(path):
                    add(
                        "edit path {0} is not a test file "
                        "(a write-tests job edits only tests/test*.py)".format(path)
                    )
            elif _under_tests(path):
                add(
                    "edit path {0} is under tests/ "
                    "(an engine may not edit tests)".format(path)
                )
        except BaseException as exc:
            add(_could_not("edit paths", exc))

    # 5 - every read path must be an existing file of the plugin
    for path in good_reads:
        try:
            outcome = _read_source(os.path.join(base, path))
            if outcome[0] == "missing":
                add(
                    "read path {0} is missing "
                    "(no such file in {1})".format(
                        path, "the tree" if flat_repo else "the plugin folder"
                    )
                )
            elif outcome[0] == "error":
                add(_could_not("read path {0}".format(path), outcome[1]))
        except BaseException as exc:
            add(_could_not("read paths", exc))

    # 6 - the test modules
    if not tests:
        add("job lists no tests (tests is empty)")
    for module in tests:
        try:
            hidden = os.path.join(hidden_dir, module + ".py") if hidden_dir else ""
            in_tree = os.path.join(base, "tests", module + ".py")
            hidden_result = _read_source(hidden) if hidden else ("missing",)
            tree_result = _read_source(in_tree)

            for result in (hidden_result, tree_result):
                if result[0] == "error":
                    add(_could_not("test module {0}".format(module), result[1]))

            hidden_exists = hidden_result[0] == "ok"
            tree_exists = tree_result[0] == "ok"
            if hidden_exists and tree_exists:
                add("{0} is both a hidden test and a file in the tree".format(module))
            elif hidden_result[0] == "missing" and tree_result[0] == "missing":
                if not (write_tests and "tests/" + module + ".py" in good_edits):
                    add(
                        "test module {0} is missing "
                        "(no hidden test and no file in the tree)".format(module)
                    )
            elif tree_exists:
                relative = os.path.join("tests", module + ".py")
                if not flat_repo:
                    relative = os.path.join(PLUGIN_DIR, relative)
                status = _git_status(tree, relative)
                if status.strip():
                    add(
                        "test module {0} is not committed "
                        "(git status reports changes)".format(module)
                    )
        except BaseException as exc:
            add(_could_not("tests", exc))

    # 7 - network imports need test_net
    if not wants_net:
        for module in tests:
            try:
                for path in _test_files(base, hidden_dir, module):
                    outcome = _read_source(path)
                    if outcome[0] == "error":
                        add(_could_not("test module {0}".format(module), outcome[1]))
                        continue
                    if outcome[0] == "ok" and _imports_network(outcome[1]):
                        add(
                            "test module {0} needs test_net "
                            "(it imports socket, socketserver or http.server)".format(module)
                        )
                        break
            except BaseException as exc:
                add(_could_not("test_net", exc))

    # 8 - secret scan on individual files
    for path in good_edits + [read for read in good_reads if read not in good_edits]:
        try:
            outcome = _read_scan_text(os.path.join(base, path))
            if outcome[0] == "error":
                add(_could_not("secret scan on {0}".format(path), outcome[1]))
                continue
            if outcome[0] != "ok":
                continue
            if step.flagged(outcome[1]):
                if path in good_edits:
                    add("{0} trips the secret scan".format(path))
                else:
                    add(
                        "{0} trips the secret scan (the job only reads it)".format(path)
                    )
        except BaseException as exc:
            add(_could_not("secret scan on {0}".format(path), exc))

    # 9 - excerpts
    try:
        excerpt = job.get("excerpt", {})
        if isinstance(excerpt, dict):
            for path, entries in excerpt.items():
                try:
                    if path not in edits and path not in reads:
                        add("excerpt path {0} is not in edit or read".format(path))
                        continue
                    if not isinstance(entries, list):
                        add("excerpt for {0} is malformed".format(path))
                        continue
                    if (
                        not isinstance(path, str)
                        or _path_problem("excerpt", path) is not None
                    ):
                        continue
                    file_path = os.path.join(base, path)
                    outcome = _read_source(file_path)
                    if outcome[0] == "missing":
                        continue
                    if outcome[0] == "error":
                        add(_could_not("excerpt for {0}".format(path), outcome[1]))
                        continue
                    source, line_count = outcome[1], outcome[2]

                    defined = set()
                    try:
                        source_tree = ast.parse(source)
                    except (SyntaxError, ValueError):
                        source_tree = None
                    if source_tree is not None:
                        for node in ast.walk(source_tree):
                            if isinstance(
                                node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                            ):
                                defined.add(node.name)

                    for entry in entries:
                        if isinstance(entry, str):
                            if entry not in defined:
                                add(
                                    "excerpt name {0} is not a def or class in {1} "
                                    "(only defs, classes or line ranges work)".format(
                                        entry, path
                                    )
                                )
                        elif (
                            isinstance(entry, list)
                            and len(entry) == 2
                            and all(
                                isinstance(number, numbers.Number)
                                and not isinstance(number, bool)
                                for number in entry
                            )
                        ):
                            first, last = entry
                            if (
                                not isinstance(first, int)
                                or not isinstance(last, int)
                                or first < 1
                                or first > last
                                or last > line_count
                            ):
                                add(
                                    "excerpt range {0} of {1} is not a valid line range".format(
                                        entry, path
                                    )
                                )
                        else:
                            add("excerpt for {0} is malformed".format(path))
                except BaseException as exc:
                    add(_could_not("excerpt", exc))
    except BaseException as exc:
        add(_could_not("excerpt", exc))

    # 10 - the packet that would be sent
    try:
        step.use_tree(tree)
    except BaseException as exc:
        add(_could_not("use_tree", exc))
    else:
        try:
            text = step.packet(job, "")
        except BaseException as exc:
            add(_could_not("packet", exc))
        else:
            try:
                ok, message = gate(text)
                if not ok:
                    add(message or "gate rejected the packet")
            except BaseException as exc:
                add(_could_not("gate", exc))
            try:
                if step.flagged(text):
                    add("secret scan hit the packet")
            except BaseException as exc:
                add(_could_not("flagged", exc))

    # 11 - names and quoted lines in the brief must be satisfiable
    try:
        brief = job.get("brief")
        if isinstance(brief, str) and brief:
            backticked = re.findall(r"(?<!`)`([^`]+)`(?!`)", brief)
            file_extensions = (
                ".py",
                ".md",
                ".json",
                ".sh",
                ".html",
                ".txt",
                ".tsv",
            )
            own_edits = {
                path[2:] if path.startswith("./") else path
                for path in edits
                if isinstance(path, str)
            }

            for token in backticked:
                if (
                    token.endswith(file_extensions)
                    and not any(character.isspace() for character in token)
                ):
                    lookup = token[2:] if token.startswith("./") else token
                    safe = _path_problem("brief", lookup) is None
                    if (
                        lookup not in own_edits
                        and not (safe and os.path.isfile(os.path.join(base, lookup)))
                    ):
                        add(
                            "brief names a file that does not exist: {0}".format(
                                token
                            )
                        )

            named_sources = []
            for path in good_edits + [
                read for read in good_reads if read not in good_edits
            ]:
                outcome = _read_source(os.path.join(base, path))
                if outcome[0] == "ok":
                    named_sources.append(outcome[1])

            for token in backticked:
                match = re.fullmatch(
                    r"([^\W\d]\w*)\((.*)\)",
                    token,
                    flags=re.DOTALL,
                )
                if match is None:
                    continue
                name = match.group(1)
                definition = re.compile(
                    r"^[ \t]*(?:def[ \t]+{0}[ \t]*\(|class[ \t]+{0}\b)".format(
                        re.escape(name)
                    ),
                    re.MULTILINE,
                )
                if not any(definition.search(source) for source in named_sources):
                    add(
                        "brief names a function that is not defined: {0}".format(
                            name
                        )
                    )

            for token in backticked:
                match = re.fullmatch(r"([^\W\d]\w*)\.([^\W\d]\w*)", token)
                if match is None:
                    continue
                module, attribute = match.groups()
                if ("." + attribute) in file_extensions:
                    continue
                module_path = os.path.join(base, module + ".py")
                if not os.path.isfile(module_path):
                    continue
                if attribute.startswith("__") and attribute.endswith("__"):
                    continue
                outcome = _read_source(module_path)
                if outcome[0] != "ok":
                    continue
                definition = re.compile(
                    r"^[ \t]*(?:def[ \t]+{0}\b|class[ \t]+{0}\b|"
                    r"{0}[ \t]*=(?!=))".format(re.escape(attribute)),
                    re.MULTILINE,
                )
                if definition.search(outcome[1]) is None:
                    add(
                        "brief names a module attribute that is not defined: "
                        "{0}".format(token)
                    )

            quoted = []
            position = 0
            while position < len(brief):
                quote = brief[position]
                if quote not in ("'", '"'):
                    position += 1
                    continue
                if (
                    quote == "'"
                    and position > 0
                    and (brief[position - 1].isalnum() or brief[position - 1] == "_")
                ):
                    position += 1
                    continue

                end = position + 1
                while end < len(brief):
                    character = brief[end]
                    if character in "\r\n":
                        break
                    if character == quote:
                        if (
                            quote == "'"
                            and end > position
                            and end + 1 < len(brief)
                            and (
                                brief[end - 1].isalnum()
                                or brief[end - 1] == "_"
                            )
                            and (
                                brief[end + 1].isalnum()
                                or brief[end + 1] == "_"
                            )
                        ):
                            end += 1
                            continue
                        text = brief[position + 1:end]
                        if len(text) >= 6:
                            quoted.append(text)
                        position = end + 1
                        break
                    end += 1
                else:
                    position += 1
                    continue
                if end >= len(brief) or brief[end] in "\r\n":
                    position += 1

            for path in good_edits:
                outcome = _read_source(os.path.join(base, path))
                if outcome[0] != "ok":
                    continue
                for text in quoted:
                    count = outcome[1].count(text)
                    if count >= 2:
                        add(
                            "brief quotes a line that occurs {0} times in {1}: "
                            "{2}".format(count, path, text[:60])
                        )
    except BaseException as exc:
        add(_could_not("brief", exc))

    return found
