#!/usr/bin/env python3
"""gt_hermes.py -- check the Hermes memory provider from a terminal (gt-hermes 0.1.0). Read-only.

    gt_hermes.py tools            the tools the provider offers a Hermes model, one per line
    gt_hermes.py status [--json]  the vault, Core rules and gt install the provider would use

Neither command writes anything. The provider itself runs inside a Hermes host; see docs/README.md
for how a host loads it. UNTESTED against a real Hermes host.

Exit: 0 ok | 1 not usable (no gt install or no vault) | 2 usage.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


from golden_thread_hermes import corelink, tools, state, vaultpath  # noqa: E402


def status():
    core = corelink.core_scripts()
    vault = rules = problem = None
    if core:
        gp = corelink.load("gt_paths")
        v = gp.find_vault()
        if v:
            try:
                vault = vaultpath.check_vault(str(v), gp)
                rules = str(vaultpath.core_rules_dir(vault, gp))
            except vaultpath.Refused as e:
                problem = str(e)
    return {"core_scripts": core, "vault": vault, "core_rules": rules, "problem": problem,
            "state_file": state.path(), "tools": len(tools.TOOLS)}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["tools"] and len(argv) == 1:
        for t in tools.TOOLS:
            print("%-14s %s" % (t.name, t.description))
        return 0
    if argv[:1] == ["status"] and len(argv) <= 2 and argv[1:] in ([], ["--json"]):
        s = status()
        if "--json" in argv:
            print(json.dumps(s, indent=2))
        else:
            for k, v in s.items():
                print("%-15s %s" % (k, v if v not in (None, "") else "-"))
        return 0 if s["core_scripts"] and s["vault"] else 1
    print(__doc__.strip().split("\n\n")[1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
