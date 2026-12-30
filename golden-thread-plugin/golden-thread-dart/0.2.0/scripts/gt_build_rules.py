#!/usr/bin/env python3
"""Turn a build job log into a named outcome and remedy.

Usage: gt_build_rules.py LOGFILE

Prints one JSON line: {"outcome", "cause", "remedy", "detail"}.
Only the judged line (cut to 200 characters) is ever printed; no other
log content is echoed. Exits 2 when the log file cannot be read.
"""

import json
import sys

DETAIL_MAX = 200

RESULT_PREFIX = "result: "
REFUSED_PREFIX = "refused: "
DID_NOT_COMMIT = "BUILD DID NOT COMMIT"


def _starts(prefix):
    return lambda line: line.startswith(prefix)


def _contains(needle):
    return lambda line: needle in line


def _blocked_or_refused_content(line):
    return "content would be refused" in line or line.startswith(
        "result: blocked"
    )


# First matching rule wins: (predicate, outcome, cause, remedy).
RULES = (
    (_starts("result: committed"), "built", "", "none"),
    (_starts("result: held for your approval"), "held", "", "review"),
    (_contains("already built"), "already_built", "", "verify"),
    (
        _contains("it needs what this job cannot send"),
        "stopped", "missing_input", "widen",
    ),
    (_contains("secrets scan"), "stopped", "secrets_scan", "owner"),
    (_blocked_or_refused_content, "stopped", "content_refused", "owner"),
    (_starts(REFUSED_PREFIX), "stopped", "bad_request", "resend"),
    (_contains("the tests cannot pass here"), "stopped", "test_env", "fix_test"),
    (
        _contains("every test passes on the unchanged copy"),
        "stopped", "tests_prove_nothing", "verify",
    ),
    (_starts("result: failed"), "stopped", "all_engines_failed", "escalate"),
)

FALLBACK = ("stopped", "unknown", "diagnose")


def judged_line(text):
    """Return the line to judge, or None when the log has none."""
    last_result = None
    last_refused = None
    last_did_not_commit = None
    for line in (text or "").splitlines():
        if line.startswith(RESULT_PREFIX):
            last_result = line
        elif line.startswith(REFUSED_PREFIX):
            last_refused = line
        if DID_NOT_COMMIT in line:
            last_did_not_commit = line
    if last_result is not None:
        return last_result
    if last_refused is not None:
        return last_refused
    return last_did_not_commit


def classify(text):
    """Classify a build job log into outcome, cause, remedy and detail."""
    line = judged_line(text)
    outcome, cause, remedy = FALLBACK
    if line is not None:
        for matches, r_outcome, r_cause, r_remedy in RULES:
            if matches(line):
                outcome, cause, remedy = r_outcome, r_cause, r_remedy
                break
    return {
        "outcome": outcome,
        "cause": cause,
        "remedy": remedy,
        "detail": (line or "")[:DETAIL_MAX],
    }


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    if len(args) != 1:
        sys.stderr.write("usage: gt_build_rules.py LOGFILE\n")
        return 2
    try:
        with open(args[0], "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except (OSError, ValueError) as exc:
        reason = getattr(exc, "strerror", None) or exc.__class__.__name__
        sys.stderr.write("gt_build_rules: cannot read log file: %s\n" % reason)
        return 2
    sys.stdout.write(json.dumps(classify(text)) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
