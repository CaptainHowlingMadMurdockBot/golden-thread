#!/usr/bin/env python3
"""gt_farm_usage_reset.py -- the Farming page's "Count afresh from now" button (gt-farm, gt 0.23.0).

    gt_farm_usage_reset.py            # farm figures count from this moment
    gt_farm_usage_reset.py clear      # back to the last 7 days

This is the SAME verb as `gt_usage.py --reset [clear]`: it only calls gt_usage.reset(). It exists because the
page's "Run this in a terminal" button runs a script from gt-farm's own scripts folder, and gt-usage's script lives
in gt's hooks folder. Display only: it writes the one small marker file gt-usage reads; no ledger, no reading and no
monthly budget cap (farm_budgets) is touched.
"""
import os
import sys
if os.path.dirname(os.path.abspath(__file__)) not in sys.path:   # a library load by path finds gt_farm_env
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm, core or gateway module
gt_farm_env.enter(__name__)  # a farm program closes its environment here (design 28 move 8); imported: no-op

HERE = os.path.dirname(os.path.abspath(__file__))
HOOKS = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "hooks")


def main(argv):
    if argv not in ([], ["clear"]):
        print("usage: gt_farm_usage_reset.py [clear]")
        return 2
    if HOOKS not in sys.path:
        sys.path.insert(0, HOOKS)
    try:
        import gt_usage
        verb = gt_usage.reset
    except (ImportError, AttributeError):
        print("gt-usage is not installed here (or is older than 0.1.13), so there is no count to restart")
        return 1
    if argv == []:
        # gt_usage keeps the reset day's bucket as the glance file holds it, and only the farm scripts can rebuild
        # the buckets from the ledger: do that first, so work done since the last packet or check is before the reset
        try:
            if HERE not in sys.path:
                sys.path.insert(0, HERE)
            import gt_farm_engines_check as EC
            EC.write_groups(None)
        except Exception:                                      # noqa: BLE001 -- a stale base is the lesser harm
            pass
    return verb(clear=argv == ["clear"])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
