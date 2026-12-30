"""
The stage list of each build chain type (the stage contract for the chain runner).
"""

CHAINS = {
    "tools": ("preflight", "tests", "build", "apply", "hidden-tests", "scan", "commit"),
    "plugin": ("preflight", "tests", "build", "apply", "hidden-tests", "scan", "commit"),
    "console": ("preflight", "tests", "build", "apply", "render", "hidden-tests", "scan", "commit"),
    "tests": ("preflight", "build", "apply", "commit"),
    "docs": ("preflight", "build", "scan", "commit"),
    "secrets": ("preflight", "tests", "build", "apply", "hidden-tests", "scan", "secrets-review", "commit"),
}


def stages(chain):
    if not isinstance(chain, str):
        chain = "tools"
    return list(CHAINS.get(chain, CHAINS["tools"]))


def run(chain, handlers, on_false):
    try:
        if not isinstance(chain, str):
            chain = "tools"
        name = chain if chain in CHAINS else "tools"
        if not isinstance(handlers, dict):
            raise TypeError("handlers must be a dict")
        done = []
        for stage in stages(chain):
            if stage not in handlers:
                done.append(stage)
                continue
            raised = False
            try:
                result = handlers[stage]()
            except Exception:
                result = None
                raised = True
            ok = False
            cause = None
            if isinstance(result, tuple) and result:
                ok = result[0] is True
                if len(result) > 1 and isinstance(result[1], str):
                    cause = result[1]
            if not ok:
                if raised:
                    cause = "stage raised"
                if on_false is not None:
                    try:
                        on_false(name, stage, cause)
                    except Exception:
                        pass
                return {"chain": name, "ok": False, "stage": stage, "cause": cause, "done": done}
            done.append(stage)
        return {"chain": name, "ok": True, "stage": None, "cause": None, "done": done}
    except Exception:
        return {"chain": "tools", "ok": False, "stage": None, "cause": "runner error", "done": []}


def next_stage(chain, stage):
    chain_stages = stages(chain)
    if not isinstance(stage, str):
        return None
    try:
        idx = chain_stages.index(stage)
    except ValueError:
        return None
    if idx + 1 >= len(chain_stages):
        return None
    return chain_stages[idx + 1]
