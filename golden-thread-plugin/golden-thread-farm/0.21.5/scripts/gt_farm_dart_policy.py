import re


SECURITY_PATH_PARTS = (
    "unlock",
    "secret",
    "lotr",
    "broker",
    "egress",
    "hostgate",
    "access",
    "auth",
    "credential",
    "keychain",
    "totp",
)

SECURITY_WORDS = re.compile(
    r"(?:secret|credential|password|token|api\s+key|private\s+key|auth|"
    r"permission|privilege|sandbox|injection|traversal|exfiltrat|egress|"
    r"unlock|grant|touch\s+id|totp|sudo|chmod|signature|cert)",
    re.IGNORECASE,
)


def item_kind(paths):
    try:
        paths = list(paths)
        if not paths:
            return "code"

        if all(str(path).endswith((".md", ".txt", ".html")) for path in paths):
            return "docs"

        if all(
            "tests" in str(path).split("/") or str(path).startswith("test_")
            for path in paths
        ):
            return "tests"
    except BaseException:
        return "code"

    return "code"


def _security_finding(findings):
    try:
        for finding in findings:
            if isinstance(finding, str) and SECURITY_WORDS.search(finding):
                return True, False
    except BaseException:
        return False, True
    return False, False


def _scan_paths(changed_paths):
    paths = []
    failed = False

    try:
        iterator = iter(changed_paths)
    except BaseException:
        return paths, True, False

    while True:
        try:
            path = next(iterator)
        except StopIteration:
            break
        except BaseException:
            return paths, True, False

        paths.append(path)
        try:
            parts = str(path).split("/")
            if any(
                marker in part.lower()
                for part in parts
                for marker in SECURITY_PATH_PARTS
            ):
                return paths, failed, True
        except BaseException:
            failed = True

    return paths, failed, False


def _result(action, why):
    return {"action": action, "why": why}


def classify_hold(findings, changed_paths, tests_passed, holds, max_holds=3):
    try:
        found_finding, finding_failed = _security_finding(findings)
        if found_finding:
            return _result("owner", "security signal requires owner review")

        paths, path_failed, found_path = _scan_paths(changed_paths)
        if found_path:
            return _result("owner", "security signal requires owner review")

        if finding_failed or path_failed:
            return _result("park", "policy input could not be evaluated")

        if tests_passed is not True:
            try:
                action = "park" if holds >= max_holds else "retry"
            except BaseException:
                return _result("park", "policy input could not be evaluated")
            return _result(action, "tests did not pass")

        if item_kind(paths) in ("docs", "tests"):
            return _result("apply", "tests passed")

        try:
            if holds < max_holds:
                return _result("retry", "held below maximum")
        except BaseException:
            return _result("park", "policy input could not be evaluated")

        return _result("apply", "tests passed after maximum holds")
    except BaseException:
        return _result("park", "policy evaluation failed closed")
