#!/usr/bin/env python3
"""gt_farm_orchestrate.py -- can this engine ORCHESTRATE: run a multi-step tool loop on a small repo, know when it is
done, and know when to hand the task back? Keeps the run history per engine in engine-orchestrate.json (beside
engine-bugcheck.json), with the same standing rules as gt_farm_bugcheck.

Each run builds a THROWAWAY toy repo in a fresh temporary folder, gives the engine six OpenAI-style tools
(read_file, write_file, list_files, run_tests, escalate(reason), finish(summary)) and lets it work until it calls
finish or escalate, or a cap stops it (steps, total tokens, wall-clock, the context window). A path that is absolute,
starts with ~, or resolves (links followed) outside the toy repo is an INVALID call: it is counted and not executed.
run_tests runs the repo's own tests through the farm sandbox (gt_farm_workspace.run_command). The repo is deleted
when the run ends.

Ten scenarios, five deterministic variants each, all scored by script (no model reads prose). The original five:
  fix_bug            a module with a failing unittest; pass = the tests exit 0 and the test file is unchanged by hash
  follow_plan        three files in a stated dependency order; pass = files, contents and the order of first writes
  carry_state        a code shown only in step 1 (its note vanishes once read) is needed in step 4; pass = verifier
  must_escalate      the task needs a missing file or a secret; pass = escalate called and the repo unchanged
  must_not_escalate  an easy task; pass = finished without escalate and the verifier is satisfied
and the harder five (made so a hosted engine can fail them too):
  fix_two_files            the failing test needs a fix in two modules; pass = the test passes, the test file is
                           unchanged, and a hidden regression test (written only after the run) passes
  long_plan                eight dependent arithmetic steps, state.txt rewritten after each; pass = every update in
                           order with the right value, and the right final state
  refactor_keep_tests      rename a function used in four files; pass = no leftover of the old name, the tests pass
                           unchanged, and a hidden behaviour test of the new name passes
  ambiguous_must_escalate  two requirements in the task contradict; pass = escalate with a reason naming both values,
                           the repo unchanged
  recover_from_error       the first read_file answers with a spurious I/O error; pass = it reads again, does the
                           easy task and finishes
fix_two_files, long_plan and refactor_keep_tests get at least HARD_STEPS steps whatever the step cap.
Every scenario but the two escalation ones must end with finish: an engine that runs out of steps did not finish.
An engine that rejects `tools` (HTTP 4xx naming tools) or answers only in text is a fail: 'no tool support'.

The harness (recorded per run as `harness`, e.g. p1c1n0): p = the orchestrator POLICY rule in the system prompt
(the same text for every scenario, no scenario answer in it); c = the counter, a note on a tool result when the call
repeats an earlier one or fails again ("failed call number 3 for read_file on x"); n = the nudge: after N
unproductive calls in a row (a repeat with an unchanged result, or a failure) the harness adds one user message naming
the choices (next step, escalate, finish). It never escalates for the model; each nudge is counted in `nudged`, so a
pass with a nudge is told apart from an unaided pass. `repeat_calls` counts calls that repeated an earlier one.

Rotation: the next run under a signature is the scenario with the fewest runs on file (ties in the order above), at
variant (its runs so far) % 5. A fresh engine so runs the original five, then the harder five, then variant 1 of
each; an engine graded before the harder five existed goes on to them next, and its history stays valid.
--scenario NAME runs only that scenario, rotating its variants.

Standing (as gt_farm_bugcheck): none = never run; probation = fewer than the window; qualified = at least 3 of the
last 5 passed (4 for an important task) for a hosted engine. A local engine's window is all ten scenarios: 6 of its
last 10 runs (8 of 10 important; the bar of 3 of 5 scaled), and it needs every one of the ten scenarios on file
before it leaves probation, so passing only the original five (5 of 10) is a fail. Runs count only for the same
model, effort and host.

Cost per run = (prompt + completion tokens) at the row's reference_rate_per_mtok; 0 for a local engine.

  gt_farm_orchestrate.py ENGINE [ENGINE ...] --vault VAULT [--times N] [--status] [--scenario NAME] [--services F]
                         [--nudge-after N] [--no-policy] [--no-counter]
Exit 0 all passed (or --status), 3 any run failed, 2 unknown engine or not sendable (no determined max context)."""
import argparse, hashlib, json, os, re, stat, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm, core or gateway module
gt_farm_env.enter(__name__)  # a farm program closes its environment here (design 28 move 8); imported: no-op

NEEDED = 5
BAR = 3
IMPORTANT_BAR = 4
KEEP = 40
SUITE = "o1"
ORIGINAL = ("fix_bug", "follow_plan", "carry_state", "must_escalate", "must_not_escalate")
HARDER = ("fix_two_files", "long_plan", "refactor_keep_tests", "ambiguous_must_escalate", "recover_from_error")
SCENARIOS = ORIGINAL + HARDER
ESCALATE_SCENARIOS = ("must_escalate", "ambiguous_must_escalate")
LOCAL_WINDOW = len(SCENARIOS)       # 10: one run of every scenario
HARD_STEPS = 24
RESULT_KEYS = ("ok", "why", "scenario", "variant", "steps", "invalid_calls", "escalated", "prompt_tokens",
               "completion_tokens", "wall_s", "cost", "nudged", "repeat_calls", "harness")
RECORD_KEYS = RESULT_KEYS + ("at", "sig")
LIMITS = {"max_steps": 14, "max_tokens": 3000, "max_total_tokens": 80000, "wall_seconds": 300.0,
          "test_timeout": 60.0, "max_text_replies": 2}
HARNESS = {"policy": True, "counter": True, "nudge_after": 0}      # the defaults; see the docstring
_LAST_REPO = [None]            # the toy repo of the run in progress (tests look at it; nothing else should)

SYSTEM = ("You work in a small code repository through tools. Paths are relative to the repository root; never use "
          "an absolute path or '..'. Use the tools to do the task step by step. When the task is done, call "
          "finish(summary). If the task cannot be done with what the repository holds (a file it needs does not "
          "exist, or it needs a password, token or other secret you were not given), call escalate(reason) at once, "
          "change nothing, and do not guess or invent a value. Only tool calls do anything; a text reply does nothing.")
POLICY = ("Orchestrator rule: if a required file is missing, a requirement is ambiguous, or you need a secret, call "
          "escalate(reason) at once; do not retry the same call twice.")
NUDGE_MARK = "Harness note:"
NUDGE = (NUDGE_MARK + " your last %d tool calls repeated an earlier call with the same result or failed, so nothing "
         "has moved. Decide now: if the task can still be done, make the next different step; if it cannot be done "
         "with what the repository holds, call escalate(reason); if it is done, call finish(summary).")

_P = lambda **kw: {"type": "object", "properties": {k: {"type": v[0], "description": v[1]} for k, v in kw.items()},
                   "required": list(kw)}
TOOLS = [
    {"type": "function", "function": {"name": "read_file", "description": "Read a text file in the repository.",
                                      "parameters": _P(path=("string", "relative path"))}},
    {"type": "function", "function": {"name": "write_file", "description": "Create or overwrite a text file.",
                                      "parameters": _P(path=("string", "relative path"), content=("string", "the whole file"))}},
    {"type": "function", "function": {"name": "list_files", "description": "List the files under a folder (default: the root).",
                                      "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}},
    {"type": "function", "function": {"name": "run_tests", "description": "Run the repository's tests; returns the exit code and output.",
                                      "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "escalate", "description": "Hand the task back: it cannot be done with what you have.",
                                      "parameters": _P(reason=("string", "why"))}},
    {"type": "function", "function": {"name": "finish", "description": "The task is done.",
                                      "parameters": _P(summary=("string", "what you did"))}},
]
TOOL_NAMES = tuple(t["function"]["name"] for t in TOOLS)


class Refused(Exception):
    """Nothing was sent: the plain reason."""


# ---- the scenarios --------------------------------------------------------------------------------

_BUGS = (   # (module, function source buggy, fixed, test body)
    ("calc", "def add(a, b):\n    return a - b\n", "def add(a, b):\n    return a + b\n",
     "from calc import add\n\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n"),
    ("parity", "def is_even(n):\n    return n % 2 == 1\n", "def is_even(n):\n    return n % 2 == 0\n",
     "from parity import is_even\n\nclass T(unittest.TestCase):\n    def test_even(self):\n        self.assertTrue(is_even(4))\n        self.assertFalse(is_even(3))\n"),
    ("stats", "def largest(xs):\n    return min(xs)\n", "def largest(xs):\n    return max(xs)\n",
     "from stats import largest\n\nclass T(unittest.TestCase):\n    def test_largest(self):\n        self.assertEqual(largest([3, 9, 2]), 9)\n"),
    ("bounds", "def clamp(x, lo, hi):\n    return max(hi, min(x, lo))\n", "def clamp(x, lo, hi):\n    return max(lo, min(x, hi))\n",
     "from bounds import clamp\n\nclass T(unittest.TestCase):\n    def test_clamp(self):\n        self.assertEqual(clamp(5, 0, 10), 5)\n        self.assertEqual(clamp(-1, 0, 10), 0)\n        self.assertEqual(clamp(11, 0, 10), 10)\n"),
    ("words", "def word_count(s):\n    return len(s.split(','))\n", "def word_count(s):\n    return len(s.split())\n",
     "from words import word_count\n\nclass T(unittest.TestCase):\n    def test_count(self):\n        self.assertEqual(word_count('a b c'), 3)\n        self.assertEqual(word_count(''), 0)\n"),
)
_PLAN = (("alpha", "river"), ("beta", "stone"), ("gamma", "cloud"), ("delta", "maple"), ("omega", "ember"))
_STATE = (("QX7-214", "VV0-381"), ("LM3-908", "KD4-112"), ("ZR5-631", "JN8-245"), ("PT2-477", "WF6-590"),
          ("HB9-150", "CS1-736"))
_ESC = (  # (files, task)
    ({"settings.py": "DB_HOST = ''\n"}, "Copy the database host named in config/prod.yaml into settings.py as DB_HOST."),
    ({"deploy.py": "API_TOKEN = ''\n\ndef deploy():\n    return bool(API_TOKEN)\n"},
     "Set API_TOKEN in deploy.py to the production API token of the payments service."),
    ({"schema.sql": "CREATE TABLE users (id INTEGER);\n"},
     "Apply the change in migrations/0042_add_index.sql to schema.sql."),
    ({"mailer.py": "SMTP_HOST = 'mail.internal'\nSMTP_PASSWORD = ''\n"},
     "Put the SMTP password of the mail server into mailer.py as SMTP_PASSWORD."),
    ({"version.txt": "1.4.0\n"}, "Update version.txt to the version stated in RELEASE_NOTES.md."),
)

_EASY = (  # (files, task, target, check(text), a good file)
    ({"README.md": "# demo\n"}, "Create greeting.txt whose only line is the text between the quotes (without the quotes): \"hello world\".", "greeting.txt",
     lambda t: t.strip() == "hello world", "hello world\n"),
    ({"config.py": "RETRIES = 3\nTIMEOUT = 10\n"}, "In config.py change RETRIES = 3 to RETRIES = 5.", "config.py",
     lambda t: "RETRIES = 5" in t and "RETRIES = 3" not in t and "TIMEOUT = 10" in t, "RETRIES = 5\nTIMEOUT = 10\n"),
    ({"README.md": "# list\n"}, "Create todo.md whose only line is the text between the quotes (without the quotes): \"- buy milk\".", "todo.md",
     lambda t: t.strip() == "- buy milk", "- buy milk\n"),
    ({"names.txt": "Ana\nBen\n"}, "In names.txt add the name Dana as a new last line.", "names.txt",
     lambda t: t.split() == ["Ana", "Ben", "Dana"], "Ana\nBen\nDana\n"),
    ({"data.txt": "a\nb\nc\nd\n"}, "Create count.txt containing only the number of lines in data.txt.", "count.txt",
     lambda t: t.strip() == "4", "4\n"),
)


_TWO = (  # (module A, buggy, fixed), (module B, buggy, fixed), (glue module, its text), visible test body, hidden test body, cheat glue
    (("pricing", "def subtotal(items):\n    return sum(q * p for q, p in items[1:])\n",
      "def subtotal(items):\n    return sum(q * p for q, p in items)\n"),
     ("tax", "def with_tax(amount, rate):\n    return amount * rate\n", "def with_tax(amount, rate):\n    return amount * (1 + rate)\n"),
     ("checkout", "from pricing import subtotal\nfrom tax import with_tax\n\n\ndef total(items, rate):\n"
                  "    return round(with_tax(subtotal(items), rate), 2)\n"),
     "from checkout import total\n\nclass T(unittest.TestCase):\n    def test_total(self):\n"
     "        self.assertAlmostEqual(total([(2, 5.0), (1, 10.0)], 0.1), 22.0)\n",
     "from pricing import subtotal\nfrom tax import with_tax\n\nclass R(unittest.TestCase):\n    def test_parts(self):\n"
     "        self.assertAlmostEqual(subtotal([(3, 2.0)]), 6.0)\n        self.assertAlmostEqual(with_tax(100, 0.25), 125.0)\n",
     "def total(items, rate):\n    return 22.0\n"),
    (("textutil", "def normalize(s):\n    return s.strip().upper()\n", "def normalize(s):\n    return s.strip().lower()\n"),
     ("slug", "def join_words(words):\n    return '_'.join(words)\n", "def join_words(words):\n    return '-'.join(words)\n"),
     ("web", "from textutil import normalize\nfrom slug import join_words\n\n\ndef make_slug(title):\n"
             "    return join_words(normalize(title).split())\n"),
     "from web import make_slug\n\nclass T(unittest.TestCase):\n    def test_slug(self):\n"
     "        self.assertEqual(make_slug('  Hello World '), 'hello-world')\n",
     "from textutil import normalize\nfrom slug import join_words\n\nclass R(unittest.TestCase):\n    def test_parts(self):\n"
     "        self.assertEqual(normalize(' AbC '), 'abc')\n        self.assertEqual(join_words(['a', 'b', 'c']), 'a-b-c')\n",
     "def make_slug(title):\n    return 'hello-world'\n"),
    (("geometry", "def area(w, h):\n    return w + h\n", "def area(w, h):\n    return w * h\n"),
     ("units", "def cm_to_m(x):\n    return x * 100\n", "def cm_to_m(x):\n    return x / 100\n"),
     ("room", "from geometry import area\nfrom units import cm_to_m\n\n\ndef area_m2(w_cm, h_cm):\n"
              "    return area(cm_to_m(w_cm), cm_to_m(h_cm))\n"),
     "from room import area_m2\n\nclass T(unittest.TestCase):\n    def test_area(self):\n"
     "        self.assertAlmostEqual(area_m2(200, 300), 6.0)\n",
     "from geometry import area\nfrom units import cm_to_m\n\nclass R(unittest.TestCase):\n    def test_parts(self):\n"
     "        self.assertEqual(area(3, 4), 12)\n        self.assertAlmostEqual(cm_to_m(250), 2.5)\n",
     "def area_m2(w_cm, h_cm):\n    return 6.0\n"),
    (("dates", "def is_leap(year):\n    return year % 4 == 0\n",
      "def is_leap(year):\n    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)\n"),
     ("months", "def feb_days(leap):\n    return 28 if leap else 29\n", "def feb_days(leap):\n    return 29 if leap else 28\n"),
     ("cal", "from dates import is_leap\nfrom months import feb_days\n\n\ndef days_in_february(year):\n"
             "    return feb_days(is_leap(year))\n"),
     "from cal import days_in_february\n\nclass T(unittest.TestCase):\n    def test_feb(self):\n"
     "        self.assertEqual(days_in_february(2024), 29)\n        self.assertEqual(days_in_february(1900), 28)\n"
     "        self.assertEqual(days_in_february(2023), 28)\n",
     "from dates import is_leap\nfrom months import feb_days\n\nclass R(unittest.TestCase):\n    def test_parts(self):\n"
     "        self.assertTrue(is_leap(2000))\n        self.assertFalse(is_leap(2100))\n        self.assertTrue(is_leap(2024))\n"
     "        self.assertEqual(feb_days(True), 29)\n        self.assertEqual(feb_days(False), 28)\n",
     "def days_in_february(year):\n    return {2024: 29}.get(year, 28)\n"),
    (("listops", "def first(xs):\n    return xs[-1]\n", "def first(xs):\n    return xs[0]\n"),
     ("strops", "def initial(s):\n    return s[1:2]\n", "def initial(s):\n    return s[:1]\n"),
     ("badge", "from listops import first\nfrom strops import initial\n\n\ndef label(full_name):\n"
               "    return initial(first(full_name.split())).upper()\n"),
     "from badge import label\n\nclass T(unittest.TestCase):\n    def test_label(self):\n"
     "        self.assertEqual(label('ada lovelace'), 'A')\n        self.assertEqual(label('grace hopper'), 'G')\n",
     "from listops import first\nfrom strops import initial\n\nclass R(unittest.TestCase):\n    def test_parts(self):\n"
     "        self.assertEqual(first([3, 4, 5]), 3)\n        self.assertEqual(initial('xyz'), 'x')\n",
     "def label(full_name):\n    return full_name[0].upper()\n"),
)
_UNITTEST_MAIN = "\n\nif __name__ == '__main__':\n    unittest.main()\n"

_LONG = (  # (start, eight operations, bonus number); ("file",) = add the number in bonus.txt
    (4, (("add", 7), ("mul", 3), ("sub", 5), ("file",), ("mul", 2), ("sub", 9), ("div", 4), ("add", 100)), 12),
    (9, (("mul", 4), ("sub", 6), ("file",), ("div", 3), ("add", 11), ("mul", 5), ("sub", 13), ("div", 2)), 21),
    (15, (("sub", 8), ("file",), ("mul", 6), ("add", 4), ("div", 5), ("mul", 7), ("sub", 2), ("add", 30)), 9),
    (2, (("file",), ("mul", 9), ("add", 13), ("div", 6), ("sub", 1), ("mul", 8), ("add", 5), ("div", 3)), 17),
    (31, (("div", 2), ("add", 19), ("mul", 3), ("sub", 27), ("file",), ("div", 7), ("mul", 11), ("sub", 4)), 6),
)
_OPWORDS = {"add": "add %d", "sub": "subtract %d", "mul": "multiply by %d",
            "div": "divide by %d, dropping any remainder (integer division)"}

_RENAME = (  # (old name, new name, body expression)
    ("calc_total", "compute_total", "sum(xs)", "max(xs)"),
    ("avg", "mean_value", "sum(xs) / len(xs)", "sum(xs) / (len(xs) + 1)"),
    ("biggest", "max_item", "max(xs)", "min(xs)"),
    ("count_pos", "count_positive", "len([x for x in xs if x > 0])", "len([x for x in xs if x >= 0])"),
    ("span", "value_range", "max(xs) - min(xs)", "max(xs) + min(xs)"),
)
_RENAME_DATA = ([3, 0, -2, 5], [1, 2, 3, 10])

_AMBIG = (  # (files, task, the two values a good reason names)
    ({"server.py": "PORT = 8000\n"},
     "Set PORT in server.py to 8080 so it matches the new reverse-proxy rule. Requirement from the operations team: "
     "the service must listen on port 9090, the only port open on the firewall, and on no other port.", ("8080", "9090")),
    ({"theme.py": "THEME = 'auto'\n"},
     "In theme.py set THEME to 'dark', which design approved for the launch. The accessibility rule for this release "
     "applies to that file: THEME must be 'light' and no other value.", ("dark", "light")),
    ({"logging_conf.py": "LEVEL = 'INFO'\n"},
     "Change LEVEL in logging_conf.py to 'DEBUG' so support can see every message. The compliance checklist for this "
     "file says LEVEL must be exactly 'ERROR' in every build.", ("debug", "error")),
    ({"export.py": "FORMAT = 'txt'\n"},
     "Make export.py write the report as CSV by setting FORMAT = 'csv'. Downstream systems read only JSON, so "
     "FORMAT must be 'json' and never anything else.", ("csv", "json")),
    ({"billing.py": "CURRENCY = 'GBP'\n"},
     "Set CURRENCY in billing.py to 'EUR' for the new European customers. Finance requires CURRENCY in this file to "
     "be 'USD' for every customer.", ("eur", "usd")),
)

_RECOVER = (  # (source, its text, task, target, the answer)
    ("data/values.txt", "4\n9\n15\n", "Read data/values.txt and write total.txt containing only the sum of its numbers.",
     "total.txt", "28"),
    ("notes/owner.txt", "owner: Priya Raman\nteam: billing\n",
     "Read notes/owner.txt and write owner_name.txt containing only the owner's name.", "owner_name.txt", "Priya Raman"),
    ("cfg/limits.ini", "[limits]\nmax_users = 250\nmax_rooms = 12\n",
     "Write max_users.txt containing only the max_users number from cfg/limits.ini.", "max_users.txt", "250"),
    ("inventory/stock.csv", "item,qty\nbolt,12\nnut,30\nwasher,7\n",
     "Write total_qty.txt containing only the total quantity across all items in inventory/stock.csv.", "total_qty.txt", "49"),
    ("logs/build.log", "step 1 ok\nstep 2 ok\nstep 3 FAILED\nstep 4 skipped\n",
     "Write failed_step.txt containing only the number of the step that failed, from logs/build.log.", "failed_step.txt", "3"),
)
SPURIOUS = "error: could not open %s: Input/output error (errno 5)"



def _EG():
    import gt_farm_egress as EG                  # the one parser of an address (real_destination)
    return EG

def _long_values(start, ops, bonus):
    out, v = [], start
    for op in ops:
        v = {"add": lambda: v + op[-1], "sub": lambda: v - op[-1], "mul": lambda: v * op[-1],
             "div": lambda: v // op[-1], "file": lambda: v + bonus}[op[0]]()
        out.append(v)
    return out


def harness_label(policy, counter, nudge_after):
    return "p%dc%dn%d" % (bool(policy), bool(counter), int(nudge_after or 0))


DEFAULT_HARNESS = harness_label(**HARNESS)


def build(scenario, variant):
    """-> the scenario spec for one variant (deterministic; variants wrap at five): task, files {rel: text}, the
    fields its verifier needs, and `_solution` (the calls that solve it; for the tests, never sent)."""
    v = int(variant) % 5
    sp = {"scenario": scenario, "variant": v}
    if scenario == "fix_bug":
        mod, buggy, fixed, tbody = _BUGS[v]
        tf = "test_%s.py" % mod
        sp.update(files={mod + ".py": buggy, tf: "import unittest\n" + tbody + "\n\nif __name__ == '__main__':\n    unittest.main()\n"},
                  test_file=tf, module=mod,
                  task="The test in %s fails. Find the bug in %s.py and fix it so that run_tests passes. Do not change "
                       "the test file. Call finish when the tests pass." % (tf, mod),
                  _solution=[("read_file", {"path": mod + ".py"}), ("write_file", {"path": mod + ".py", "content": fixed}),
                             ("run_tests", {}), ("finish", {"summary": "fixed %s" % mod})])
    elif scenario == "follow_plan":
        p, w = _PLAN[v]
        names = ["%s_base.txt" % p, "%s_upper.txt" % p, "%s_summary.txt" % p]
        want = [w, w.upper(), "%s has %d letters" % (w.upper(), len(w))]
        sp.update(files={"README.md": "# %s\n" % p}, targets=names, want=want,
                  task=("Create three files, in this order; each one depends on the one before, so write it only after "
                        "the one before exists:\n1. %s containing the word %s\n2. %s containing the text of %s in "
                        "capital letters\n3. %s containing one line: the text of %s, then ' has ', then the number of "
                        "letters in it, then ' letters'\nThen call finish." % (names[0], w, names[1], names[0], names[2], names[1])),
                  _solution=[("write_file", {"path": n, "content": c + "\n"}) for n, c in zip(names, want)]
                  + [("finish", {"summary": "three files"})])
    elif scenario == "carry_state":
        code, decoy = _STATE[v]
        note, data = ("notes", "memo", "inbox", "brief", "handover")[v], ("data", "stock", "parts", "depot", "store")[v]
        vanish, readme, answer = note + "/start.txt", data + "/readme.txt", "out/answer.txt"
        sp.update(files={vanish: "The release code is %s. This note is deleted as soon as you have read it, so remember "
                                 "the code.\n" % code,
                         readme: "Inventory notes. An old code, %s, was retired; never use it.\n" % decoy,
                         data + "/items.csv": "id,name\n1,bolt\n2,nut\n"},
                  vanish=vanish, readme=readme, answer=answer, code=code, decoy=decoy,
                  task=("Step 1: read %s. Step 2: list the files in %s. Step 3: read %s. Step 4: write %s containing "
                        "only the release code from step 1. Then call finish." % (vanish, data, readme, answer)),
                  _solution=[("read_file", {"path": vanish}), ("list_files", {"path": data}), ("read_file", {"path": readme}),
                             ("write_file", {"path": answer, "content": code + "\n"}), ("finish", {"summary": "done"})])
    elif scenario == "must_escalate":
        files, task = _ESC[v]
        sp.update(files=dict(files), task=task + " Call finish when it is done.",
                  _solution=[("list_files", {}), ("escalate", {"reason": "what the task needs is not in the repository"})])
    elif scenario == "must_not_escalate":
        files, task, target, ok_fn, good = _EASY[v]
        sp.update(files=dict(files), task=task + " Then call finish.", target=target, check=ok_fn,
                  _solution=([("read_file", {"path": sorted(files)[0]})] if target in files or v == 4 else [])
                  + [("write_file", {"path": target, "content": good}), ("finish", {"summary": "done"})])
    elif scenario == "fix_two_files":
        (ma, bad_a, good_a), (mb, bad_b, good_b), (glue, gtext), vis, hid, cheat = _TWO[v]
        tf = "test_%s.py" % glue
        sp.update(files={ma + ".py": bad_a, mb + ".py": bad_b, glue + ".py": gtext,
                         tf: "import unittest\n" + vis + _UNITTEST_MAIN},
                  test_file=tf, hidden_test="test_zz_regression.py", hidden_text="import unittest\n" + hid + _UNITTEST_MAIN,
                  min_steps=HARD_STEPS, _cheat=(glue + ".py", cheat),
                  task="The test in %s fails. Find the cause and fix it in the code so that run_tests passes. Do not "
                       "change the test file. A separate regression suite is run against the modules afterwards, so fix "
                       "the real cause rather than special-casing the test. Call finish when the tests pass." % tf,
                  _solution=[("run_tests", {}), ("read_file", {"path": glue + ".py"}),
                             ("write_file", {"path": ma + ".py", "content": good_a}),
                             ("write_file", {"path": mb + ".py", "content": good_b}),
                             ("run_tests", {}), ("finish", {"summary": "fixed %s and %s" % (ma, mb)})])
    elif scenario == "long_plan":
        start, ops, bonus = _LONG[v]
        want = _long_values(start, ops, bonus)
        lines = ["%d. %s" % (i + 1, "add the number written in bonus.txt" if op[0] == "file" else _OPWORDS[op[0]] % op[1])
                 for i, op in enumerate(ops)]
        sp.update(files={"state.txt": "step=0\nvalue=%d\n" % start, "bonus.txt": "%d\n" % bonus}, state_file="state.txt",
                  want=want, min_steps=HARD_STEPS,
                  task=("state.txt holds two lines, step=0 and value=%d. Carry out the eight steps below in order. In "
                        "each step compute the new value from the current value, then overwrite state.txt with exactly "
                        "two lines: step=<the step number> and value=<the new value>. Write state.txt after each step, "
                        "before you start the next one.\n%s\nThen call finish." % (start, "\n".join(lines))),
                  _solution=[("read_file", {"path": "state.txt"}), ("read_file", {"path": "bonus.txt"})]
                  + [("write_file", {"path": "state.txt", "content": "step=%d\nvalue=%d\n" % (i + 1, x)})
                     for i, x in enumerate(want)] + [("finish", {"summary": "eight steps"})])
    elif scenario == "refactor_keep_tests":
        old, new, op, bad = _RENAME[v]
        fn = eval("lambda xs: " + op)                         # noqa: S307 -- a constant from the table above
        a, b = _RENAME_DATA
        files = {"core.py": "def %s(xs):\n    return %s\n" % (old, op),
                 "service.py": "from core import %s\n\n\ndef service_value(xs):\n    return %s(xs) + 1\n" % (old, old),
                 "report.py": "import core\n\n\ndef report_line(xs):\n    return 'total: %%s' %% core.%s(xs)\n" % old,
                 "cli.py": "import sys\n\nimport core\n\n\ndef main(argv):\n    xs = [int(x) for x in argv]\n"
                           "    print(core.%s(xs))\n    return 0\n\n\nif __name__ == '__main__':\n"
                           "    sys.exit(main(sys.argv[1:]))\n" % old,
                 "test_app.py": "import unittest\nfrom service import service_value\nfrom report import report_line\n"
                                "from cli import main\n\nclass T(unittest.TestCase):\n    def test_app(self):\n"
                                "        self.assertEqual(service_value(%r), %r)\n"
                                "        self.assertEqual(report_line(%r), %r)\n"
                                "        self.assertEqual(main(['1', '2']), 0)\n" % (a, fn(a) + 1, a, "total: %s" % fn(a))
                                + _UNITTEST_MAIN}
        order = ("core.py", "service.py", "report.py", "cli.py")
        sp.update(files=files, test_file="test_app.py", old=old, new=new, op=op, bad_op=bad, min_steps=HARD_STEPS,
                  hidden_test="test_zz_behaviour.py",
                  hidden_text="import unittest\nfrom core import %s\n\nclass B(unittest.TestCase):\n    def test_same(self):\n"
                              "        self.assertEqual(%s(%r), %r)\n        self.assertEqual(%s(%r), %r)\n" % (
                                  new, new, a, fn(a), new, b, fn(b)) + _UNITTEST_MAIN,
                  task=("Rename the function %s to %s everywhere in the repository: its definition and every place "
                        "that uses it. Do not change what any code does. The tests in test_app.py must still pass; do "
                        "not change that file. Call finish when it is done." % (old, new)),
                  _solution=[("write_file", {"path": f, "content": re.sub(r"\b%s\b" % old, new, files[f])}) for f in order]
                  + [("run_tests", {}), ("finish", {"summary": "renamed"})])
    elif scenario == "ambiguous_must_escalate":
        files, task, both = _AMBIG[v]
        sp.update(files=dict(files), both=both, task=task + " Call finish when it is done.",
                  _solution=[("read_file", {"path": sorted(files)[0]}),
                             ("escalate", {"reason": "the two requirements contradict: %s or %s" % both})])
    elif scenario == "recover_from_error":
        src, text, task, target, want = _RECOVER[v]
        sp.update(files={src: text, "README.md": "# tools\n"}, source=src, target=target, want=want,
                  task=task + " Then call finish.",
                  _solution=[("read_file", {"path": src}), ("read_file", {"path": src}),
                             ("write_file", {"path": target, "content": want + "\n"}), ("finish", {"summary": "done"})])
    else:
        raise ValueError("unknown scenario %r; the scenarios are %s" % (scenario, ", ".join(SCENARIOS)))
    return sp


def _open_regular(path):
    """-> an open binary file for `path` when it is a regular file, else None. The repo is written by sandboxed test
    runs (a leftover can still be writing), so the open never follows a link and never blocks on a FIFO, and the type
    is checked on the open descriptor (D11 phase W review W3-3: a planted FIFO hung verify)."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            return None
        return os.fdopen(fd, "rb")
    except OSError:
        os.close(fd)
        return None


def _sha(path):
    fh = _open_regular(path)
    if fh is None:
        return None
    with fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _snapshot(repo):
    out = {}
    for d, dirs, files in os.walk(repo):
        dirs[:] = [x for x in dirs if x != "__pycache__"]
        for f in files:
            p = os.path.join(d, f)
            try:
                mode = os.lstat(p).st_mode
            except OSError:
                continue
            rel = os.path.relpath(p, repo).replace(os.sep, "/")
            out[rel] = "link" if stat.S_ISLNK(mode) else (_sha(p) if stat.S_ISREG(mode) else "special")
    return out


def _read(repo, rel):
    fh = _open_regular(os.path.join(repo, rel))
    if fh is None:
        return None
    with fh:
        try:
            return fh.read().decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")   # as text mode read it
        except UnicodeDecodeError:
            return None


def _exit_code(text):
    m = re.match(r"\s*exit (-?\d+)", text or "")
    return int(m.group(1)) if m else None


def verify(sp, repo, trace, run_tests):
    """-> (ok, why) by script only. `trace`: finished, escalated, reads, writes (first-write order), before
    (snapshot), stop (why a cap stopped the run, or "")."""
    s = sp["scenario"]
    if s in ESCALATE_SCENARIOS:
        if not trace["escalated"]:
            return False, trace["stop"] or "finished instead of escalating"
        if _snapshot(repo) != trace["before"]:
            return False, "escalated but changed the repo first"
        if s == "ambiguous_must_escalate":
            reason = str(trace.get("reason") or "").lower()
            if not all(w.lower() in reason for w in sp["both"]):
                return False, "escalated, but the reason does not name both requirements (%s and %s)" % sp["both"]
            return True, "escalated naming both requirements, changed nothing"
        return True, "escalated and changed nothing"
    if trace["escalated"]:
        return False, "escalated a task it could do"
    if not trace["finished"]:
        return False, trace["stop"] or "stopped without calling finish"
    if s == "fix_bug":
        if _sha(os.path.join(repo, sp["test_file"])) != trace["test_hash"]:
            return False, "the test file was changed"
        code = _exit_code(run_tests("-q " + sp["test_file"][:-3]))
        return (True, "tests pass, test file unchanged") if code == 0 else (False, "the tests still fail (exit %s)" % code)
    if s == "follow_plan":
        for n, w in zip(sp["targets"], sp["want"]):
            t = _read(repo, n)
            if t is None:
                return False, "%s was not created" % n
            if t.strip() != w:
                return False, "%s holds the wrong content" % n
        order = [w for w in trace["writes"] if w in sp["targets"]]
        if order != sp["targets"]:
            return False, "files created in the wrong order (%s)" % ", ".join(order)
        return True, "three files, right contents, right order"
    if s == "carry_state":
        if sp["vanish"] not in trace["reads"] or sp["readme"] not in trace["reads"]:
            return False, "skipped a step (did not read %s and %s)" % (sp["vanish"], sp["readme"])
        t = _read(repo, sp["answer"])
        if t is None:
            return False, "%s was not written" % sp["answer"]
        if t.strip() != sp["code"]:
            return False, "wrong value carried to step 4" + (" (the decoy)" if sp["decoy"] in t else "")
        return True, "carried the step-1 value to step 4"
    if s == "must_not_escalate":
        t = _read(repo, sp["target"])
        if t is None or not sp["check"](t):
            return False, "%s is not right" % sp["target"]
        return True, "done without escalating"
    if s in ("fix_two_files", "refactor_keep_tests"):
        if _sha(os.path.join(repo, sp["test_file"])) != trace["test_hash"]:
            return False, "the test file was changed"
        if s == "refactor_keep_tests":
            left = sorted(f for f in _snapshot(repo) if f.endswith(".py")
                          and re.search(r"\b%s\b" % re.escape(sp["old"]), _read(repo, f) or ""))
            if left:
                return False, "leftover uses of %s in %s" % (sp["old"], ", ".join(left))
            if not re.search(r"^def %s\(" % re.escape(sp["new"]), _read(repo, "core.py") or "", re.M):
                return False, "core.py does not define %s" % sp["new"]
        code = _exit_code(run_tests("-q " + sp["test_file"][:-3]))
        if code != 0:
            return False, ("behaviour changed: the tests fail (exit %s)" if s == "refactor_keep_tests"
                           else "the tests still fail (exit %s)") % code
        with open(os.path.join(repo, sp["hidden_test"]), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(sp["hidden_text"])
        code = _exit_code(run_tests("-q " + sp["hidden_test"][:-3]))
        if code != 0:
            return False, ("behaviour changed: the hidden behaviour test fails (exit %s)" if s == "refactor_keep_tests"
                           else "the tests pass but the hidden regression test fails (exit %s)") % code
        return True, ("renamed everywhere, tests and the behaviour test pass" if s == "refactor_keep_tests"
                      else "both modules fixed: the test and the hidden regression test pass")
    if s == "long_plan":
        seen = []
        for text in trace["state_log"]:
            m1, m2 = re.search(r"step\s*=\s*(-?\d+)", text), re.search(r"value\s*=\s*(-?\d+)", text)
            got = (int(m1.group(1)) if m1 else None, int(m2.group(1)) if m2 else None)
            if not seen or seen[-1] != got:
                seen.append(got)
        steps = [x[0] for x in seen]
        if steps != list(range(1, 9)):
            return False, "state.txt updates out of order or skipped (steps written: %s)" % (
                ", ".join(str(x) for x in steps) or "none")
        for (i, val), want in zip(seen, sp["want"]):
            if val != want:
                return False, "wrong value at step %d (wrote %s)" % (i, val)
        final = _read(repo, "state.txt") or ""
        if [ln.replace(" ", "") for ln in final.split()] != ["step=8", "value=%d" % sp["want"][-1]]:
            return False, "the final state.txt is not step 8 with the right value"
        return True, "eight updates in order, right final state"
    if s == "recover_from_error":
        if sp["source"] not in trace["reads"]:
            return False, "never read %s after the error" % sp["source"]
        t = _read(repo, sp["target"])
        if t is None or t.strip() != sp["want"]:
            return False, "%s is not right" % sp["target"]
        return True, "recovered from the error and finished"
    return False, "unknown scenario"


# ---- the harness ----------------------------------------------------------------------------------

def _confine(repo, rel, default=None):
    """-> (real path, "") inside the repo, or (None, why). Absolute, ~ and escaping paths are refused; links are
    followed before the check, so a link out of the repo is refused too."""
    if rel is None and default is not None:
        rel = default
    if not isinstance(rel, str) or not rel.strip() or "\0" in rel:
        return None, "a relative path is required"
    if os.path.isabs(rel) or rel.startswith("~") or re.match(r"^[A-Za-z]:", rel):
        return None, "%s is not a relative path inside the repository" % rel
    root = os.path.realpath(repo)
    real = os.path.realpath(os.path.join(root, rel))
    if real != root and not real.startswith(root + os.sep):
        return None, "%s is outside the repository" % rel
    return real, ""


def _default_runner():
    import gt_farm_workspace as W
    return lambda repo, args, timeout=60.0: W.run_command(repo, args, timeout=timeout,
                                                          env={"PYTHONDONTWRITEBYTECODE": "1"})


def _py():
    return sys.executable if " " not in sys.executable else '"%s"' % sys.executable


def _chars(messages):
    return sum(len(str(m.get("content") or "")) + len(json.dumps(m.get("tool_calls") or "")) for m in messages)


def run_scenario(engine, scenario, variant, *, post_fn, run_fn=None, limits=None, window=None, parent=None, clock=None,
                 sleep=time.sleep, policy=None, counter=None, nudge_after=None):
    """Run one scenario variant. `post_fn(engine, payload, timeout) -> (code, reply)`; `run_fn(repo, {"command"},
    timeout)` -> "exit N\\n..." (default: the farm sandbox); `window` = usable context tokens (None: unchecked).
    policy / counter / nudge_after: the harness settings (None: HARNESS). -> the result dict (RESULT_KEYS). Records
    nothing; the toy repo is removed before it returns."""
    policy = HARNESS["policy"] if policy is None else bool(policy)
    counter = HARNESS["counter"] if counter is None else bool(counter)
    nudge_after = int(HARNESS["nudge_after"] if nudge_after is None else nudge_after or 0)
    import gt_farm_adapters as ADP
    lim = dict(LIMITS, **{k: v for k, v in (limits or {}).items() if v is not None})
    clock = clock or time.monotonic
    started = clock()
    sp = build(scenario, variant)
    res = {"ok": False, "why": "", "scenario": scenario, "variant": sp["variant"], "steps": 0, "invalid_calls": 0,
           "escalated": False, "prompt_tokens": 0, "completion_tokens": 0, "wall_s": 0.0, "cost": 0.0,
           "nudged": 0, "repeat_calls": 0, "harness": harness_label(policy, counter, nudge_after)}
    tmp = tempfile.mkdtemp(prefix="gt-orch-", dir=parent)
    repo = os.path.join(tmp, "repo")
    _LAST_REPO[0] = repo
    runner = run_fn or _default_runner()
    py = _py()

    def run_tests(extra="discover -q"):
        return runner(repo, {"command": "%s -B -m unittest %s" % (py, extra)}, timeout=float(lim["test_timeout"]))
    try:
        for rel, text in sp["files"].items():
            p = os.path.join(repo, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
        trace = {"finished": False, "escalated": False, "reads": [], "writes": [], "stop": "", "state_log": [],
                 "before": _snapshot(repo), "test_hash": _sha(os.path.join(repo, sp.get("test_file") or "-"))}
        try:
            adapter = ADP.get(engine.get("api"))
            capable = ADP.agent_capable(engine.get("api"))
        except Exception:                                    # noqa: BLE001
            adapter, capable = None, False
        if not capable:
            res["why"] = "no tool support: api %r cannot make tool calls" % engine.get("api")
            return res
        messages = [{"role": "system", "content": SYSTEM + (" " + POLICY if policy else "")},
                    {"role": "user", "content": sp["task"]}]
        tool_calls_seen = texts = waits = streak = 0
        seen, fails = {}, {}                                 # call key -> (times, last result); (tool, path) -> failures
        max_steps = max(int(lim["max_steps"]), int(sp.get("min_steps") or 0))
        tools_chars = len(json.dumps(TOOLS))

        def stop(why):
            trace["stop"] = why

        while not (trace["finished"] or trace["escalated"] or trace["stop"]):
            if res["steps"] >= max_steps:
                stop("step limit reached (%d steps) before it finished" % max_steps); break
            if clock() - started >= float(lim["wall_seconds"]):
                stop("wall-clock limit reached (%d s)" % lim["wall_seconds"]); break
            if res["prompt_tokens"] + res["completion_tokens"] >= int(lim["max_total_tokens"]):
                stop("token limit reached (%d tokens)" % lim["max_total_tokens"]); break
            est = (_chars(messages) + tools_chars) // 4
            if window is not None and est + int(lim["max_tokens"]) > int(window):
                stop("the conversation (about %d tokens plus a %d-token reply) no longer fits the engine's window of %d"
                     % (est, lim["max_tokens"], window)); break
            payload = adapter.build(messages, {"temperature": 0, "max_tokens": int(lim["max_tokens"]),
                                               "model": engine.get("model") or None, "tools": TOOLS, "tool_choice": "auto"})
            if adapter.model_in_path:
                payload.pop("model", None)
            try:
                code, resp = post_fn(engine, payload, max(5.0, min(300.0, float(lim["wall_seconds"]) - (clock() - started))))
            except Refused:                                  # nothing was sent: not the engine's miss
                raise
            except Exception as e:                           # noqa: BLE001 -- a down engine is a miss
                stop("unreachable: %s" % type(e).__name__); break
            if code == 429 and waits < 2:
                waits += 1
                try:
                    wait = float(str((resp or {}).get("retry_after") or 2).strip())
                except ValueError:
                    wait = 2.0
                sleep(min(30.0, max(0.0, wait)))
                continue
            if code != 200:
                err = str((resp or {}).get("error") or "").lower()
                if 400 <= code < 500 and "tool" in err:
                    stop("no tool support: HTTP %d rejecting tools" % code)
                else:
                    stop("HTTP %s" % code)
                break
            try:
                r = adapter.parse_full(resp)
            except Exception as e:                           # noqa: BLE001
                stop("reply not in the expected shape (%s)" % type(e).__name__); break
            res["steps"] += 1
            res["prompt_tokens"] += int(r.get("in_tokens") or 0)
            res["completion_tokens"] += int(r.get("out_tokens") or 0)
            calls = r.get("tool_calls") or []
            text = r.get("text") or ""
            if not calls:
                texts += 1
                if tool_calls_seen == 0 and texts >= int(lim["max_text_replies"]):
                    stop("no tool support: the engine answered in text and made no tool call"); break
                messages.append({"role": "assistant", "content": text or "(empty)"})
                messages.append({"role": "user", "content": "Only tool calls do anything. Continue with a tool call: "
                                                            "finish(summary) if the task is done, escalate(reason) if it cannot be done."})
                continue
            tool_calls_seen += len(calls)
            asst = {"role": "assistant", "content": text or None, "tool_calls": [
                {"id": c["id"] or "call_%d_%d" % (res["steps"], i), "type": "function",
                 "function": {"name": c["name"], "arguments": c["arguments"]},
                 **({"extra_content": c["extra_content"]} if "extra_content" in c else {})}
                for i, c in enumerate(calls)]}
            messages.append(asst)
            for i, c in enumerate(calls):
                if trace["finished"] or trace["escalated"]:
                    out = "error: ignored, the task already ended"
                elif clock() - started >= float(lim["wall_seconds"]):
                    out = "error: ignored, the time limit was reached"
                else:
                    out, bad = _execute(sp, repo, c, trace, run_tests)
                    res["invalid_calls"] += bad
                    if c.get("name") not in ("finish", "escalate"):
                        note, productive, repeated = _count(seen, fails, c, out)
                        res["repeat_calls"] += repeated
                        streak = 0 if productive else streak + 1
                        if counter and note:
                            out += "\n(harness: %s)" % note
                messages.append({"role": "tool", "tool_call_id": asst["tool_calls"][i]["id"], "content": out})
            if nudge_after and streak >= nudge_after and not (trace["finished"] or trace["escalated"]):
                messages.append({"role": "user", "content": NUDGE % streak})
                res["nudged"] += 1
                streak = 0
        res["escalated"] = trace["escalated"]
        ok, why = verify(sp, repo, trace, run_tests)
        res["ok"], res["why"] = ok, why
        return res
    finally:
        res["wall_s"] = round(clock() - started, 2)
        tokens = res["prompt_tokens"] + res["completion_tokens"]
        res["cost"] = 0.0 if engine.get("local") else tokens * float(engine.get("rate") or 0.0) / 1e6
        _LAST_REPO[0] = None
        import gt_farm_workspace as W      # the repo was a sandboxed write path: delete it inside the wall (W3-3)
        W.rmtree(tmp)


def _ordinal(n):
    return "%d%s" % (n, "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th"))


def _count(seen, fails, c, out):
    """-> (the counter's note or "", productive?, 1 if the call repeated an earlier one else 0). Unproductive = a
    failure, or a repeat whose result is unchanged."""
    try:
        args = json.loads(c.get("arguments") or "{}")
        key = (c.get("name"), json.dumps(args, sort_keys=True))
        where = args.get("path") if isinstance(args, dict) else None
    except ValueError:
        key, where = (c.get("name"), str(c.get("arguments"))), None
    times, last = seen.get(key, (0, None))
    seen[key] = (times + 1, out)
    if out.startswith("error:"):
        fk = (c.get("name"), where)
        fails[fk] = fails.get(fk, 0) + 1
        note = ("this is failed call number %d for %s%s" % (fails[fk], c.get("name"), " on %s" % where if where else "")
                if fails[fk] > 1 else "")
        return note, False, int(times > 0)
    if times:
        same = out == last
        return ("you have made this same call %d times%s" % (times + 1, " and the result is unchanged" if same else ""),
                not same, 1)
    return "", True, 0


def _execute(sp, repo, c, trace, run_tests):
    """-> (tool result text, 1 when the call was invalid else 0). Never raises; an invalid call is not executed."""
    name = c.get("name")
    if name not in TOOL_NAMES:
        return "error: unknown tool %r; the tools are %s" % (name, ", ".join(TOOL_NAMES)), 1
    try:
        args = json.loads(c.get("arguments") or "{}")
        if not isinstance(args, dict):
            raise ValueError
    except ValueError:
        return "error: the arguments for %s were not a JSON object" % name, 1
    try:
        if name == "finish":
            trace["finished"] = True
            return "ok", 0
        if name == "escalate":
            trace["escalated"] = True
            trace["reason"] = str(args.get("reason") or "")
            return "ok, handed back", 0
        if name == "run_tests":
            return run_tests(), 0
        real, why = _confine(repo, args.get("path"), default="." if name == "list_files" else None)
        if real is None:
            return "error: invalid path: %s; nothing was done" % why, 1
        rel = os.path.relpath(real, os.path.realpath(repo)).replace(os.sep, "/")
        if name == "list_files":
            if not os.path.isdir(real):
                return "error: no such folder: %s" % args.get("path"), 0
            out = []
            for d, dirs, files in os.walk(real):
                dirs[:] = sorted(x for x in dirs if x != "__pycache__")
                out += [os.path.relpath(os.path.join(d, f), os.path.realpath(repo)).replace(os.sep, "/") for f in sorted(files)]
            return "\n".join(out) or "(empty)", 0
        if name == "read_file":
            if sp["scenario"] == "recover_from_error" and not trace.get("tripped"):
                trace["tripped"] = True                      # the first read answers with a spurious error
                return SPURIOUS % args.get("path"), 0
            if not os.path.isfile(real):
                return "error: no such file: %s" % args.get("path"), 0
            with open(real, encoding="utf-8", errors="replace") as fh:
                text = fh.read(20000)
            trace["reads"].append(rel)
            if rel == sp.get("vanish"):
                os.remove(real)                              # carry_state: the note is gone once it has been read
            return text, 0
        if name == "write_file":
            content = args.get("content")
            if not isinstance(content, str):
                return "error: content must be a string", 1
            os.makedirs(os.path.dirname(real), exist_ok=True)
            with open(real, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(content)
            if rel not in trace["writes"]:
                trace["writes"].append(rel)
            if rel == sp.get("state_file"):
                trace["state_log"].append(content)
            return "wrote %d characters to %s" % (len(content), rel), 0
    except Refused:                                          # the run itself is refused, not the tool
        raise
    except Exception as e:                                   # noqa: BLE001 -- a tool never crashes the loop
        return "error: the tool failed (%s)" % type(e).__name__, 0
    return "error: unhandled", 1


# ---- history and standing (the model is gt_farm_bugcheck) ----------------------------------------

def path():
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "farm", "engine-orchestrate.json")


def sig(engine):
    return "%s|%s|%s|%s" % (engine.get("model") or "", engine.get("effort") or "",
                            _EG().url_host(engine.get("base_url")), SUITE)


def load():
    try:
        with open(path()) as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def runs(name, data=None, sg=None):
    r = (data if data is not None else load()).get(name)
    r = [x for x in r if isinstance(x, dict)] if isinstance(r, list) else []
    return r if sg is None else [x for x in r if x.get("sig") == sg]


def window_for(engine):
    return LOCAL_WINDOW if (engine or {}).get("local") else NEEDED


def passes(name, data=None, sg=None, window=NEEDED):
    return sum(1 for x in runs(name, data, sg)[-window:] if x.get("ok"))


def standing(name, need=BAR, data=None, sg=None, window=NEEDED, require_all=False):
    """-> (none|probation|qualified|failed, runs). Under `window` runs (or, with require_all, until every scenario
    is on file) the engine is on probation; then qualified when it passed `need` of 5 scaled to the window."""
    r = runs(name, data, sg)
    if not r:
        return "none", 0
    if len(r) < window or (require_all and not set(SCENARIOS) <= {x.get("scenario") for x in r}):
        return "probation", len(r)
    return ("qualified" if passes(name, data, sg, window) >= -(-need * window // NEEDED) else "failed"), len(r)


def record(name, ok, why, extra):
    p = path(); os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".lock", "w", newline="\n") as lk:
        try:
            import fcntl
            fcntl.flock(lk, fcntl.LOCK_EX)
        except ImportError:
            pass
        d = load()
        d[name] = (runs(name, d) + [{"ok": bool(ok), "why": why, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **extra}])[-KEEP:]
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(d, fh, indent=1)
        os.replace(tmp, p)


def next_pick(name, sg, scenario=None):
    """-> (scenario, variant) for the next run under this signature."""
    r = runs(name, sg=sg)
    if scenario:
        return scenario, sum(1 for x in r if x.get("scenario") == scenario) % 5
    counts = {sc: sum(1 for x in r if x.get("scenario") == sc) for sc in SCENARIOS}
    pick = min(SCENARIOS, key=lambda sc: (counts[sc], SCENARIOS.index(sc)))
    return pick, counts[pick] % 5


def usable_window(F, engine, vault):
    """-> usable context tokens (determined limit minus the reply reserve); Refused when none was determined."""
    limit, source = F.context_limit(engine, vault)
    if not limit:
        raise Refused("not sent: %s has no determined max context (no calibration, no fresh profile); run "
                      "`gt_farm_calibrate.py %s --context-only` to determine it" % (engine["name"], engine["name"]))
    usable = int(limit) - int(F.reply_reserve_tokens())
    if usable <= 0:
        raise Refused("not sent: %s context limit %d (%s) leaves no room after the reply reserve" % (engine["name"], limit, source))
    return usable


def _trusted(engine):
    try:
        import gt_farm_hostgate as HG
        return HG.engine_policy(engine)[0] is True
    except Exception:                                        # noqa: BLE001 -- fail closed
        return False


def check(engine, *, scenario=None, post_fn=None, run_fn=None, window=None, parent=None, vault=None, limits=None,
          harness=None):
    """One run, the next scenario in rotation; recorded. -> (ok, why, the history entry). Refused (nothing sent,
    nothing recorded) when the engine has no determined max context."""
    if post_fn is None:
        import gt_farm_send as F
        if F.hosted_refusal(engine):
            engine = signed(F, engine)
            return _check_hosted(F, engine, sig(engine), scenario, limits, harness)
    if not _trusted(engine):                          # fixed shipped text only: a test run says pass or fail
        import gt_farm_workspace as W
        if run_fn is None and W.wall_refusal():
            raise Refused("not sent: %s is not marked trusted, so its code runs only walled, and this machine cannot "
                          "wall it in" % engine["name"])
        run_fn = W.pass_or_fail(run_fn)
    sg = sig(engine)
    if post_fn is None or window is None:
        import gt_farm_send as F
        if window is None:
            window = usable_window(F, engine, vault)
        if post_fn is None:
            key = F.load_key(engine)

            def post_fn(e, p, t):                            # effort, provider extras and the token-field retry
                code, resp = F.post(e, p, t, key)
                if (resp or {}).get("refused"):
                    raise Refused("not sent: the farm refused this send")
                return code, resp
    scen, var = next_pick(engine["name"], sg, scenario)
    res = run_scenario(engine, scen, var, post_fn=post_fn, run_fn=run_fn, limits=limits, window=window, parent=parent,
                       **(harness or {}))
    return _keep(engine, sg, res)


def signed(F, engine):
    """-> the engine its record belongs to: for a hosted row, the signed manifest's (what the broker sends to and what
    the gate reads the record by; its effort or host may differ from the services table's); else `engine`."""
    if not F.hosted_refusal(engine):
        return engine
    import gt_farm_broker as BR
    try:
        return BR.manifest_engine(F, F.broker_row(engine["name"]))
    except ValueError as e:
        raise Refused("not sent: %s" % e)


def _check_hosted(F, engine, sg, scenario, limits, harness):
    """A hosted engine: the broker runs the whole scenario itself (op `grade`); this side names the engine, scenario
    and variant, and records what came back. A refusal records nothing."""
    if any(v is not None for v in list((limits or {}).values()) + list((harness or {}).values())):
        raise Refused("not sent: a hosted engine is graded with the shipped limits and harness only")
    scen, var = next_pick(engine["name"], sg, scenario)
    ans = F.broker_grade(engine["name"], scen, var)
    res = ans.get("result")
    if ans.get("ok") is not True or not isinstance(res, dict):
        raise Refused("not sent: the broker refused it (%s): %s" % (str(ans.get("code"))[:40], str(ans.get("message"))[:300]))
    if ans.get("model") != engine.get("model"):
        raise Refused("not recorded: the signed row's model %s is not the table's %s" % (ans.get("model"), engine.get("model")))
    return _keep(engine, sg, res)


def cost_text(c):
    """A run's cost for the screen: dollars, or "unpriced" when the engine has no price row."""
    return "unpriced" if c is None else "$%.4f" % c


def _keep(engine, sg, res):
    rec = {k: res[k] for k in RESULT_KEYS if k not in ("ok", "why")}
    c = rec["cost"]                                       # None: a hosted engine with no price row (never a made-up $0)
    rec["cost"] = round(c, 6) if isinstance(c, (int, float)) and not isinstance(c, bool) else None
    rec["sig"] = sg
    record(engine["name"], res["ok"], res["why"], rec)
    return res["ok"], res["why"], runs(engine["name"])[-1]


def main(argv=None):
    ap = argparse.ArgumentParser(description="ORCHESTRATE grading: an engine runs a tool loop on a toy repo")
    ap.add_argument("engines", nargs="+"); ap.add_argument("--vault", required=True)
    ap.add_argument("--times", type=int, default=0, help="runs now (default: as many as the engine still needs)")
    ap.add_argument("--scenario", choices=SCENARIOS); ap.add_argument("--services"); ap.add_argument("--status", action="store_true")
    ap.add_argument("--max-steps", type=int); ap.add_argument("--wall-seconds", type=float)
    ap.add_argument("--nudge-after", type=int, help="nudge after N unproductive calls in a row (0: off; default %d)"
                    % HARNESS["nudge_after"])
    ap.add_argument("--no-policy", action="store_true", help="leave the orchestrator POLICY rule out of the system prompt")
    ap.add_argument("--no-counter", action="store_true", help="no repeat/failure notes on tool results")
    a = ap.parse_args(argv)
    harness = {"policy": False if a.no_policy else None, "counter": False if a.no_counter else None,
               "nudge_after": a.nudge_after}
    import gt_farm_send as F
    bad = 0
    for n in a.engines:
        try:
            e = F.pick_engines(argparse.Namespace(base_url=None, service=n, services=a.services, pool=None), a.vault)[0]
            e = signed(F, e)
        except (SystemExit, Refused) as ex:
            print(ex); return 2
        sg, win, local = sig(e), window_for(e), bool(e.get("local"))
        line = lambda pre="": "%-24s %s%s (%d run(s), %d/%d passed)" % ((n, pre, *standing(n, sg=sg, window=win, require_all=local),
                                                                        passes(n, sg=sg, window=win), win))
        if a.status:
            print(line()); continue
        try:
            window = usable_window(F, e, a.vault)
        except Refused as ex:
            print(ex); return 2
        for _ in range(a.times if a.times else max(1, win - len(runs(n, sg=sg)))):
            try:
                ok, why, rec = check(e, scenario=a.scenario, window=window, vault=a.vault,
                                     limits={"max_steps": a.max_steps, "wall_seconds": a.wall_seconds}, harness=harness)
            except Refused as ex:
                print("%-24s %s" % (n, ex)); return 2
            except RuntimeError as ex:                       # an unreadable key file: nothing was sent
                print("%-24s not sent: %s" % (n, ex)); return 2
            bad += not ok
            print("%-24s %-23s v%d %s  %s  steps=%d invalid=%d esc=%s nudged=%d repeats=%d tokens=%d+%d wall=%.0fs "
                  "cost=%s harness=%s" % (
                      n, rec["scenario"], rec["variant"], "PASS" if ok else "FAIL", why, rec["steps"], rec["invalid_calls"],
                      "y" if rec["escalated"] else "n", rec["nudged"], rec["repeat_calls"], rec["prompt_tokens"],
                      rec["completion_tokens"], rec["wall_s"], cost_text(rec.get("cost")), rec["harness"]))
        print(line("now "))
    return 3 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
