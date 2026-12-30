"""Checks the SHAPE of invoice.py. The behaviour is checked by test_invoice.py."""
import ast
import os
import unittest

MAX_STATEMENTS = 12


def _source():
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "invoice.py"), encoding="utf-8") as fh:
        return fh.read()


def _statements(func):
    """Statements inside `func`, nested blocks included, nested functions and classes left out."""
    count, stack = 0, list(func.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            continue                                  # a docstring
        count += 1
        for field in ("body", "orelse", "finalbody"):
            stack.extend(getattr(node, field, []) or [])
        for handler in getattr(node, "handlers", []) or []:
            stack.extend(handler.body)
    return count


class StructureTests(unittest.TestCase):
    def setUp(self):
        self.source = _source()
        self.tree = ast.parse(self.source)
        self.funcs = [n for n in self.tree.body if isinstance(n, ast.FunctionDef)]

    def test_render_is_still_public(self):
        render = [f for f in self.funcs if f.name == "render"]
        self.assertEqual(len(render), 1, "invoice.py must still define render")
        self.assertEqual([a.arg for a in render[0].args.args], ["lines", "tax_percent"])

    def test_split_into_helper_functions(self):
        self.assertGreaterEqual(len(self.funcs), 3, "render should call at least two helper functions")

    def test_no_function_is_long(self):
        for f in ast.walk(self.tree):
            if isinstance(f, ast.FunctionDef):
                self.assertLessEqual(_statements(f), MAX_STATEMENTS,
                                     "%s has more than %d statements" % (f.name, MAX_STATEMENTS))

    def test_money_formatting_is_written_once(self):
        docstrings = set()
        for scope in ast.walk(self.tree):
            if isinstance(scope, (ast.Module, ast.FunctionDef, ast.ClassDef)) and ast.get_docstring(scope, clean=False):
                docstrings.add(id(scope.body[0].value))
        dollars = [n for n in ast.walk(self.tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                   and "$" in n.value and id(n) not in docstrings]
        self.assertLessEqual(len(dollars), 1, "the dollar formatting is copy-pasted %d times" % len(dollars))


if __name__ == "__main__":
    unittest.main()
