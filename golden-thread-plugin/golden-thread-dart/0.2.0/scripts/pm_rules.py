"""Post-mortem: rank the findings and count the rounds they cover.

Sort: `rounds` (the number of rounds the finding matched, set here from its `keys`) largest first; ties by rule
name, then by the first name ("" when the finding has no names). `covered` is the size of the union of all the
findings' keys, so a round two findings share is counted once."""


def rank(findings):
    """-> {"findings": the sorted copies, each with `rounds`; "covered": rounds in at least one finding}."""
    ranked = []
    covered = set()
    for finding in findings:
        item = dict(finding)
        keys = [tuple(key) for key in item.get("keys") or []]
        item["rounds"] = len(keys)
        covered.update(keys)
        ranked.append(item)
    ranked.sort(key=lambda f: (-f["rounds"], f.get("rule", ""), (f.get("names") or [""])[0]))
    return {"findings": ranked, "covered": len(covered)}
