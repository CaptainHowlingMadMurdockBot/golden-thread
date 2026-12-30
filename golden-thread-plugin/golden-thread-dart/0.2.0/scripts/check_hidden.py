#!/usr/bin/env python3
"""check_hidden.py: check a hidden test's "behaviour unchanged" cases BEFORE a DART job is sent.

A hidden test usually fails on the unchanged tree only because the new name or argument is missing, which hides a wrong
assertion about the OLD behaviour until several engines have failed on it (W6, 2026-12-12). So: stub the new names with
do-nothing stand-ins in a throwaway copy of the tree and run the hidden module's `test_unchanged_*` tests there. They
assert behaviour the change keeps, so they must pass.

  check_hidden.py --tree PLUGIN_ROOT --test FILE [--stub REL::QUALNAME::KWARG] [--stub REL::QUALNAME] ...

--stub REL::Class.method::follow  the function exists; accept and ignore a new keyword argument `follow`
--stub REL::Class.new_name        the function is new; a stand-in that returns None
Exit: 0 pass, or no test_unchanged_* test | 1 a test_unchanged_* test fails: the test is wrong | 2 cannot check."""
import argparse
import ast
import os
import re
import shlex
import shutil
import subprocess  # noqa: F401  (not used to run hidden tests: they run only in the box)
import sys
import tempfile

PREFIX = "test_unchanged_"


class Cannot(Exception):
    pass


def _find(tree, parts):
    """-> (the ClassDef that holds the last name, or None for module level; the FunctionDef or None)."""
    body, owner = tree.body, None
    for p in parts[:-1]:
        owner = next((n for n in body if isinstance(n, ast.ClassDef) and n.name == p), None)
        if owner is None:
            raise Cannot("class %s not found" % p)
        body = owner.body
    fn = next((n for n in body if isinstance(n, ast.FunctionDef) and n.name == parts[-1]), None)
    return owner, fn


def stub(path, qualname, kwarg=None):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    owner, fn = _find(ast.parse(text), qualname.split("."))
    lines = text.splitlines(True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    name = qualname.split(".")[-1]
    if kwarg:
        if fn is None:
            raise Cannot("function %s not found" % qualname)
        if fn.decorator_list:
            raise Cannot("%s is decorated: stub it by hand" % qualname)
        pad = " " * fn.col_offset
        orig = "_gtorig_" + name
        lines[fn.lineno - 1] = lines[fn.lineno - 1].replace("def %s(" % name, "def %s(" % orig, 1)
        # the original is bound as a default: inside a class body its name is in scope now, not when called
        lines.insert(fn.end_lineno, "\n%sdef %s(*a, _o=%s, **k):\n%s    k.pop(%r, None)\n%s    return _o(*a, **k)\n"
                     % (pad, name, orig, pad, kwarg, pad))
    elif fn is None:
        if owner is None:
            lines.append("\n\ndef %s(*a, **k):\n    return None\n" % name)
        else:
            pad = " " * owner.body[0].col_offset
            lines.insert(owner.end_lineno, "\n%sdef %s(*a, **k):\n%s    return None\n" % (pad, name, pad))
    with open(path, "w", encoding="utf-8") as f:
        f.write("".join(lines))


def unchanged_tests(test_file):
    with open(test_file, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    return [n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name.startswith(PREFIX)]


def _bound_names(target, out):
    """The names an assignment target binds: Name targets, including inside tuple, list and starred targets."""
    if isinstance(target, ast.Name):
        out.add(target.id)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for e in target.elts:
            _bound_names(e, out)
    elif isinstance(target, ast.Starred):
        _bound_names(target.value, out)


def _top_level_names(path):
    """The names a module defines at top level (def, class, assignment or import); a missing file defines nothing."""
    try:
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
    except (OSError, SyntaxError, ValueError):
        return set()
    names = set()
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(n.name)
        elif isinstance(n, ast.Assign):
            for t in n.targets:
                _bound_names(t, names)
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
            names.add(n.target.id)
        elif isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name):
            names.add(n.target.id)
        elif isinstance(n, ast.Import):
            for al in n.names:
                names.add(al.asname or al.name.split(".")[0])
        elif isinstance(n, ast.ImportFrom):
            for al in n.names:
                if al.name != "*":
                    names.add(al.asname or al.name)
    return names


def _local_names(fn):
    """The names a function or lambda binds itself: its parameters and its own assignments, not nested scopes'."""
    names = set()
    args = fn.args
    for a in args.args + args.posonlyargs + args.kwonlyargs:
        names.add(a.arg)
    for a in (args.vararg, args.kwarg):
        if a:
            names.add(a.arg)

    def scan(node):
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            if isinstance(ch, ast.Name) and isinstance(ch.ctx, (ast.Store, ast.Del)):
                names.add(ch.id)
            scan(ch)

    for st in (fn.body if isinstance(fn.body, list) else [fn.body]):
        scan(st)
    return names


def _attribute_uses(node, shadowed, aliases, out):
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        inner = set(shadowed) | _local_names(node)
        for st in (node.body if isinstance(node.body, list) else [node.body]):
            _attribute_uses(st, inner, aliases, out)
        return
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        mod = aliases.get(node.value.id)
        if mod is not None and node.value.id not in shadowed:
            out.add((mod, node.attr))
    for ch in ast.iter_child_nodes(node):
        _attribute_uses(ch, shadowed, aliases, out)


def unstated(test_path, root, edit, brief):
    """-> sorted list of 'module.name': names the test file takes from a module the job edits (a from-import, or an
    attribute use through an import alias) that the file under root does not define at top level and the brief does
    not contain as a whole word. An alias shadowed inside a function or lambda is not the module there; methods on
    other objects are not followed; a test that cannot be parsed gives []."""
    try:
        with open(test_path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
    except (OSError, SyntaxError, ValueError):
        return []
    mods = {os.path.splitext(os.path.basename(e))[0]: e for e in edit}
    aliases, wanted = {}, set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for al in n.names:
                base = al.name.split(".")[0]
                if base in mods:
                    aliases[al.asname or base] = base
        elif isinstance(n, ast.ImportFrom) and not n.level and n.module:
            base = n.module.split(".")[0]
            if base in mods:
                for al in n.names:
                    if al.name != "*":
                        wanted.add((base, al.name))
    _attribute_uses(tree, set(), aliases, wanted)
    defined, missing = {}, []
    for mod, name in sorted(wanted):
        rel = mods[mod]
        if rel not in defined:
            defined[rel] = _top_level_names(os.path.join(root, rel))
        if name not in defined[rel] and not re.search(r"\b%s\b" % re.escape(name), brief or ""):
            missing.append("%s.%s" % (mod, name))
    return missing


def _dart_step():
    """dart_step, imported lazily; it sits beside this script."""
    try:
        import dart_step
    except ImportError:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import dart_step
    return dart_step


class _NeverRaised(Exception):
    pass


def check(tree, test_file, stubs, box=None):
    """-> (exit code, text). box(root) -> run; run(one shell command string) -> (rc, output, timed_out), confined.
    box defaults to dart_step.write_run. The hidden tests run only through box, never as a host subprocess."""
    if not unchanged_tests(test_file):
        return 0, "no %s* test in %s: nothing to check" % (PREFIX, os.path.basename(test_file))
    D = _dart_step()
    if box is None:
        box = D.write_run
    not_run = getattr(D, "NotRun", None) or _NeverRaised
    py = getattr(D, "PY", None) or "python3"
    with tempfile.TemporaryDirectory() as tmp:
        root = os.path.join(tmp, "plugin")
        shutil.copytree(tree, root, symlinks=True, ignore=shutil.ignore_patterns("__pycache__", ".git"))
        try:
            for spec in stubs:
                parts = spec.split("::")
                if len(parts) not in (2, 3):
                    raise Cannot("bad --stub %r" % spec)
                stub(os.path.join(root, parts[0]), parts[1], parts[2] if len(parts) == 3 else None)
        except (Cannot, OSError, SyntaxError) as e:
            return 2, "cannot stub: %s" % e
        module = os.path.splitext(os.path.basename(test_file))[0]
        shutil.copyfile(test_file, os.path.join(root, "tests", module + ".py"))
        command = "cd tests && %s -B -m unittest -k %s %s" % (shlex.quote(str(py)), shlex.quote(PREFIX),
                                                              shlex.quote(module))
        try:
            run = box(root)
            rc, output, timed_out = run(command)
        except not_run as e:
            return 2, "cannot check: the confined run did not happen: %s" % e
    output = output or ""
    if timed_out:
        return 2, "cannot check: the confined run timed out:\n" + output[-3000:]
    if rc or "Ran 0 tests" in output:
        return 1, "a behaviour-unchanged test fails on the unchanged behaviour, so the test is wrong:\n" + output[-3000:]
    return 0, "%s: its %s* tests pass on the unchanged behaviour" % (module, PREFIX)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="check_hidden.py")
    ap.add_argument("--tree", required=True)
    ap.add_argument("--test", required=True, action="append")
    ap.add_argument("--stub", action="append", default=[])
    a = ap.parse_args(argv)
    worst = 0
    for t in a.test:
        code, text = check(a.tree, t, a.stub)
        print(text)
        worst = max(worst, code)
    return worst


if __name__ == "__main__":
    sys.exit(main())
