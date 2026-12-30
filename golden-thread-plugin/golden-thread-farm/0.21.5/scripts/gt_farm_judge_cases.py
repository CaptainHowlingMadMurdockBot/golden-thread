"""Check judge cases and judge command observations.

Pure functions, standard library only. Values are tested by exact type, so a
subclass cannot substitute its own comparison, decoding or lookup behaviour.
"""

_REQUIRED = ("name", "surface", "argv", "expect")
_OPTIONAL = ("files", "stdin")
_SURFACES = ("command",)
_EXPECT_ORDER = ("exit", "stdout", "stderr")
_OBSERVATION_TYPES = {
    "ran": bool,
    "timed_out": bool,
    "truncated": bool,
    "cleanup_confirmed": bool,
    "exit": int,
    "stdout": bytes,
    "stderr": bytes,
}


def _label(key):
    """Describe a key without calling methods on an unknown object."""
    return repr(key) if type(key) is str else "(non-string key)"


def _is_relative_path(path):
    if type(path) is not str:
        return False
    return all(part not in ("", ".", "..") for part in path.split("/"))


def _is_utf8(text):
    if type(text) is not str:
        return False
    try:
        text.encode("utf-8")
        return True
    except Exception:
        return False


def _matcher_ok(matcher):
    if type(matcher) is not dict or len(matcher) != 1:
        return False
    (kind, text), = matcher.items()
    if type(kind) is not str or type(text) is not str:
        return False
    return kind == "equals" or (kind == "contains" and text != "")


def _expect_problems(expect):
    if type(expect) is not dict or not expect:
        return ["expect must be a non-empty dict"]
    problems = []
    for key, value in expect.items():
        if type(key) is not str or key not in _EXPECT_ORDER:
            problems.append("unknown expect key " + _label(key))
        elif key == "exit":
            if type(value) is not int:
                problems.append("expect exit must be an int")
        elif not _matcher_ok(value):
            problems.append(
                "expect %s must be {'equals': str} or "
                "{'contains': non-empty str}" % key)
        else:
            text = next(iter(value.values()))
            if not _is_utf8(text):
                problems.append(
                    "expect %s text cannot be encoded as UTF-8" % key)
    return problems


def _case_problems(case):
    if type(case) is not dict:
        return ["case must be a dict"]
    problems = []
    for key in case:
        if type(key) is not str or key not in _REQUIRED + _OPTIONAL:
            problems.append("unknown key " + _label(key))
    for key in _REQUIRED:
        if key not in case:
            problems.append("missing key " + repr(key))

    if "name" in case:
        name = case["name"]
        if type(name) is not str or not name:
            problems.append("name must be a non-empty str")
    if "surface" in case:
        surface = case["surface"]
        if type(surface) is not str or surface not in _SURFACES:
            problems.append("surface must be 'command'")
    if "argv" in case:
        argv = case["argv"]
        if (type(argv) is not list or not argv
                or any(type(item) is not str for item in argv)):
            problems.append("argv must be a non-empty list of str")
        else:
            for item in argv:
                if not _is_utf8(item):
                    problems.append("argv item cannot be encoded as UTF-8")
                if "\0" in item:
                    problems.append("argv item contains NUL")
    if "expect" in case:
        problems.extend(_expect_problems(case["expect"]))
    if "files" in case:
        files = case["files"]
        if type(files) is not dict:
            problems.append("files must be a dict")
        else:
            for path, content in files.items():
                if type(path) is str:
                    if not _is_utf8(path):
                        problems.append(
                            "file path cannot be encoded as UTF-8 " + _label(path))
                    if "\0" in path:
                        problems.append(
                            "file path contains NUL " + _label(path))
                if not _is_relative_path(path):
                    problems.append("bad file path " + _label(path))
                if type(content) is not str:
                    problems.append(
                        "file content must be a str for " + _label(path))
                elif not _is_utf8(content):
                    problems.append(
                        "file content cannot be encoded as UTF-8 for " + _label(path))
            paths = [p for p in files if type(p) is str]
            for p1 in paths:
                parts1 = p1.split("/")
                for p2 in paths:
                    if p1 == p2:
                        continue
                    parts2 = p2.split("/")
                    if len(parts1) < len(parts2) and parts2[:len(parts1)] == parts1:
                        problems.append(
                            "file path %s is a parent folder of %s" % (
                                _label(p1), _label(p2)))
    if "stdin" in case:
        stdin = case["stdin"]
        if type(stdin) is not str:
            problems.append("stdin must be a str")
        elif not _is_utf8(stdin):
            problems.append("stdin cannot be encoded as UTF-8")
    return problems


def _expects_conflict(left, right):
    """Whether no single answer can satisfy both expect dicts."""
    for key in _EXPECT_ORDER:
        if key not in left or key not in right:
            continue
        first, second = left[key], right[key]
        if key == "exit":
            if first != second:
                return True
        elif "equals" in first and "equals" in second:
            if first["equals"] != second["equals"]:
                return True
        elif "equals" in first and "contains" in second:
            if second["contains"] not in first["equals"]:
                return True
        elif "contains" in first and "equals" in second:
            if first["contains"] not in second["equals"]:
                return True
    return False


def check_cases(cases):
    """Return a list of problem strings; an empty list means the set is good.

    At least two cases must have expectations that no single exit code,
    stdout and stderr answer could satisfy.
    """
    if type(cases) is not list or not cases:
        return ["cases must be a non-empty list"]
    problems = []
    names = set()
    expects = []
    for index, case in enumerate(cases):
        prefix = "case %d: " % index
        problems.extend(prefix + text for text in _case_problems(case))
        if type(case) is not dict:
            continue
        name = case.get("name")
        if type(name) is str and name:
            if name in names:
                problems.append(prefix + "duplicate name " + repr(name))
            names.add(name)
        expect = case.get("expect")
        # Only well-formed expect values are safe and meaningful to compare.
        if not _expect_problems(expect):
            expects.append(expect)
    if not any(_expects_conflict(left, right)
               for index, left in enumerate(expects)
               for right in expects[index + 1:]):
        problems.append(
            "at least two cases must have conflicting expect values")
    return problems


def _matches(matcher, output):
    try:
        text = output.decode("utf-8", "strict")
    except UnicodeDecodeError:
        return False
    if "equals" in matcher:
        return text == matcher["equals"]
    return matcher["contains"] in text


def _observation_usable(observation):
    if type(observation) is not dict:
        return False
    for key, kind in _OBSERVATION_TYPES.items():
        if key not in observation or type(observation[key]) is not kind:
            return False
    return (observation["ran"]
            and not observation["timed_out"]
            and observation["cleanup_confirmed"])


def judge_command(case, observation):
    """Judge one observation against a case that check_cases has accepted.

    Truncated output always fails; 'failed' still lists only the expect keys
    that missed on what was captured, so it can be empty in that situation.
    """
    if not _observation_usable(observation):
        return {"result": "blocked", "failed": []}
    expect = case["expect"]
    failed = []
    for key in _EXPECT_ORDER:
        if key not in expect:
            continue
        if key == "exit":
            met = observation[key] == expect[key]
        else:
            met = _matches(expect[key], observation[key])
        if not met:
            failed.append(key)
    result = "fail" if failed or observation["truncated"] else "pass"
    return {"result": result, "failed": failed}
