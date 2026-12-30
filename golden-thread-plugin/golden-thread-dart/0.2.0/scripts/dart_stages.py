"""DART stage list and the skipped-stage check."""

STAGES = (
    "prior",
    "brief",
    "queue",
    "tests",
    "build",
    "hidden-tests",
    "review",
    "scan",
    "commit",
    "record",
)

REQUIRED_BEFORE_COMMIT = STAGES[:STAGES.index("commit")]


def parse(text):
    """The stages a comma-separated text names, in order; ValueError says what is wrong with it."""
    names = tuple(n.strip() for n in text.split(",") if n.strip())
    if not names:
        raise ValueError("the stage list is empty")
    last = -1
    for i, name in enumerate(names):
        if name not in STAGES:
            raise ValueError("unknown stage: " + name)
        if name in names[:i]:
            raise ValueError("stage named twice: " + name)
        if STAGES.index(name) < last:
            raise ValueError("stage out of order: " + name)
        last = STAGES.index(name)
    if "commit" not in names:
        raise ValueError("the stage list has no commit stage")
    return names


def problem(results, required=None):
    """Return "" when a commit is allowed, else one line saying why not. `required` is the job's own stage list."""
    if not isinstance(results, dict):
        return "stage results are not a dict"
    need = REQUIRED_BEFORE_COMMIT if required is None else [n for n in required if n in REQUIRED_BEFORE_COMMIT]
    for name in need:
        if name not in results:
            return "stage missing: " + name
        if results[name] is not True:
            return "stage failed: " + name
    return ""
