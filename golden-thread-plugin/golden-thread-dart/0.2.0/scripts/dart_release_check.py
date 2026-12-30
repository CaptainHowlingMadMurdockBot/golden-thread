"""Check release criterion 2: every DART chain exists with its stages."""
import os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

_TOOLS = ("preflight", "tests", "build", "apply", "hidden-tests", "scan", "commit")

EXPECTED = {
    "tools": _TOOLS,
    "plugin": _TOOLS,
    "console": ("preflight", "tests", "build", "apply", "render",
                "hidden-tests", "scan", "commit"),
    "tests": ("preflight", "build", "apply", "commit"),
    "docs": ("preflight", "build", "scan", "commit"),
    "secrets": ("preflight", "tests", "build", "apply", "hidden-tests",
                "scan", "secrets-review", "commit"),
}


def _bad_expected():
    return {"criterion": 2, "met": False, "chains": {}, "missing_chains": []}


def check_chains(chains=None, expected=None):
    try:
        if expected is None:
            expected = EXPECTED
        if not isinstance(expected, dict):
            return _bad_expected()
        if chains is None:
            try:
                import dart_chain
                chains = dart_chain.CHAINS
            except Exception:
                chains = {}
        entries = {}
        missing_chains = []
        for name, exp in list(expected.items()):
            exp_list = list(exp) if isinstance(exp, (tuple, list)) else []
            actual = None
            if isinstance(chains, dict):
                try:
                    val = chains.get(name) if name in chains else None
                except Exception:
                    val = None
                if isinstance(val, (tuple, list)) and all(
                        isinstance(s, str) for s in val):
                    actual = list(val)
            if actual is None:
                entries[name] = {"exists": False, "stages_ok": False,
                                 "missing": list(exp_list), "extra": []}
                missing_chains.append(name)
                continue
            missing = [s for s in exp_list if s not in actual]
            extra = []
            for s in actual:
                if s not in exp_list and s not in extra:
                    extra.append(s)
            entries[name] = {"exists": True, "stages_ok": actual == exp_list,
                             "missing": missing, "extra": extra}
        met = bool(entries) and all(
            e["exists"] and e["stages_ok"] for e in entries.values())
        return {"criterion": 2, "met": met, "chains": entries,
                "missing_chains": missing_chains}
    except Exception:
        return _bad_expected()


def _fmt(items):
    try:
        items = list(items)
    except Exception:
        items = []
    return ", ".join(str(i) for i in items) if items else "none"


def report_lines(result):
    try:
        if not isinstance(result, dict) or not isinstance(
                result.get("chains"), dict):
            return ["criterion 2: NOT MET"]
        lines = ["criterion 2: MET" if result.get("met") is True
                 else "criterion 2: NOT MET"]
        for name, e in result["chains"].items():
            if not isinstance(e, dict):
                lines.append("  %s: missing chain" % (name,))
            elif e.get("stages_ok"):
                lines.append("  %s: ok" % (name,))
            elif not e.get("exists"):
                lines.append("  %s: missing chain" % (name,))
            else:
                lines.append("  %s: stages differ (missing: %s; extra: %s)" % (
                    name, _fmt(e.get("missing")), _fmt(e.get("extra"))))
        return lines
    except Exception:
        return ["criterion 2: NOT MET"]


def main(argv=None):
    result = check_chains()
    for line in report_lines(result):
        print(line)
    return 0 if result.get("met") is True else 1


if __name__ == "__main__":
    sys.exit(main())
