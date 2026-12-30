import dart_chain


def _make_handler(step):
    def handler():
        try:
            result = step()
        except SystemExit as exc:
            if isinstance(exc.code, str):
                return (False, exc.code)
            raise
        except Exception:
            return (False, "stage raised")
        if result is True or result is None:
            return (True, None)
        if result is False:
            return (False, None)
        if isinstance(result, str):
            return (False, result)
        if (isinstance(result, tuple) and len(result) == 2
                and isinstance(result[0], bool)
                and (result[1] is None or isinstance(result[1], str))):
            return (result[0], result[1])
        return (False, None)

    return handler


def run_flow(chain, steps, on_false=None):
    try:
        handlers = {}
        for name, step in steps.items():
            handlers[name] = _make_handler(step)
        return dart_chain.run(chain, handlers, on_false)
    except Exception:
        return {"chain": "tools", "ok": False, "stage": None,
                "cause": "runner error", "done": []}


def stage_steps(names):
    if not isinstance(names, list):
        return {}
    return {name: (lambda: True) for name in names if isinstance(name, str)}
