#!/usr/bin/env python3
"""gt_farm_open.py -- the sealed terminal where the OWNER opens a farm-sending period (0.23.0; owner 2026-11-28: "any
period I have opened").

    python3 gt_farm_open.py [--days N]                     the owner types the days to open
    python3 -I <installed gt_farm_open.py> open <hex id>    the script re-run by itself, the sealed form

WHY. The farm refuses a packet sent after the current period ends. The farm honours only the record this command
writes, ~/.claude/golden-thread/broker/period.json, signed through gt unlock with Touch ID / Windows Hello
(gt_integrity.sign_farm_period, asked as gt_unlock_client.call("sign_farm_period", ...); the authority checks the
days, computes the period and words the prompt itself, and answers only this installed file run exactly as
`python3 -I <it> open <hex id>` from a person's terminal with no Claude Code session above it). Every farm send
verifies the signature itself (gt_farm_broker.period_check).

The first form never contacts the authority: it only writes the request and re-runs itself through os.execv as the
sealed command line, because the authority answers no other. The days come from `--days N`, else the
`farm_period_days` setting in ~/.claude/vault-config.json, else 7; a value that is not digits 1 to 30 is usage and
nothing is written.

The second form reads the request, removes it, and asks the authority once. The reply holds {id, ends_at, lock,
proof, shown}; the record written is exactly {id, ends_at, lock, proof} with proof exactly {factor, nonce, sig,
requester} -- `shown` and anything else is never written. The signature is verified before the record is written
(mode 600).

Exit: 0 opened | 1 refused, declined, no terminal, or a write failed | 2 usage. Never a traceback.
"""
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)                 # -I leaves the script's folder off sys.path
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm or core module
gt_farm_env.enter(__name__)  # noqa: E402 -- run as the sealed program: every GT_* and unkept variable is gone

import secrets as _rand  # noqa: E402

import gt_farm_corpus_lib as L  # noqa: E402
import gt_farm_levels as LV  # noqa: E402

ID_RE = re.compile(r"\A[0-9a-f]{8,64}\Z")             # the authority's FARM_ARGV_ID
USAGE = ("usage: python3 gt_farm_open.py [--days N]   (1 to 30 days; default: the farm_period_days setting, else 7)\n"
         "       python3 -I gt_farm_open.py open <hex id>")
MIN_DAYS = 1
MAX_DAYS = 30
DEFAULT_DAYS = 7
SETTING_KEY = "farm_period_days"


def request_path(run_id):
    return os.path.join(LV.farm_dir(), "period-requests", run_id + ".json")


def period_path():
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "broker", "period.json")


def _setting_days():
    """The farm_period_days setting: digits only, 1 to 30. No file, no key or empty: the default. Wrong: None."""
    try:
        import json  # noqa: PLC0415
        with open(os.path.join(os.path.expanduser("~"), ".claude", "vault-config.json"), encoding="utf-8") as fh:
            data = json.load(fh)
            if not isinstance(data, dict):
                return None
            v = data.get(SETTING_KEY)
    except FileNotFoundError:
        return DEFAULT_DAYS
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    if v is None or v == "":
        return DEFAULT_DAYS
    s = str(v).strip()
    if not re.fullmatch(r"[0-9]{1,4}", s) or not MIN_DAYS <= int(s) <= MAX_DAYS:
        return None
    return int(s)


def _days(argv):
    """The days to open, or None for usage. `--days` wins over any setting; a bad setting is never the default."""
    if not argv:
        return _setting_days()
    if len(argv) == 2 and argv[0] == "--days":
        s = str(argv[1]).strip()
        if re.fullmatch(r"[0-9]{1,4}", s) and MIN_DAYS <= int(s) <= MAX_DAYS:
            return int(s)
        return None
    return None


def _terminal():
    return sys.stdin.isatty() and sys.stdout.isatty()


def _open(run_id, out=print):
    try:
        if not _terminal():
            print("gt_farm_open.py open runs only at a person's own terminal (stdin and stdout a terminal)",
                  file=sys.stderr)
            return 1
        import json  # noqa: PLC0415
        try:
            with open(request_path(run_id), encoding="utf-8") as fh:
                days = json.load(fh)["days"]
        except (OSError, ValueError, KeyError, TypeError):
            days = None
        try:
            os.remove(request_path(run_id))
        except OSError:
            pass
        if type(days) is not int or not MIN_DAYS <= days <= MAX_DAYS:
            out("No readable request for %s: nothing was written." % run_id)
            return 1
        gi = L._gi()
        if not gi.unlock_enabled():
            out("gt unlock must be on (with Touch ID or Windows Hello). Nothing was written.")
            return 1
        try:
            reply = gi.ask_to_sign(L._core("gt_unlock_client"), "sign_farm_period", {"days": days},
                                   timeout=gi.FARM_SIGN_WAIT_S)
        except Exception:                              # noqa: BLE001 -- a decline (gt_ipc.IpcError) or any failure
            out("The authority did not sign a period. Nothing was written.")
            return 1
        if not isinstance(reply, dict) or not all(k in reply for k in ("id", "ends_at", "lock", "proof")) \
                or not isinstance(reply["proof"], dict) \
                or not all(k in reply["proof"] for k in ("factor", "nonce", "sig", "requester")):
            out("The authority's reply is not a period record. Nothing was written.")
            return 1
        record = {"id": reply["id"], "ends_at": reply["ends_at"], "lock": reply["lock"],
                  "proof": {k: reply["proof"][k] for k in ("factor", "nonce", "sig", "requester")}}
        ok, why = gi.verify_farm_period(record)
        if ok is not True:
            out("The authority's signature does not hold: %s. Nothing was written." % why)
            return 1
        try:
            LV.write_private_json(period_path(), record)
        except OSError:
            out("The period record could not be written. Nothing was written.")
            return 1
        out("Signed and recorded: sending is open until %s."
            % time.strftime("%a %d %b %H:%M", time.localtime(record["ends_at"])))
        return 0
    except Exception as e:                             # noqa: BLE001 -- never a traceback
        out("Refused: %s. Nothing was written." % type(e).__name__)
        return 1


def main(argv=None, out=print):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "open":
        if len(argv) != 2 or not ID_RE.match(argv[1]):
            print(USAGE, file=sys.stderr)
            return 2
        return _open(argv[1], out)
    days = _days(argv)
    if days is None:
        print(USAGE, file=sys.stderr)
        return 2
    if not _terminal():
        print("gt_farm_open.py runs only at a person's own terminal (stdin and stdout a terminal)", file=sys.stderr)
        return 1
    rid = _rand.token_hex(8)
    try:
        LV.write_private_json(request_path(rid), {"days": days})
        sys.stdout.flush()
        os.execv(sys.executable, [sys.executable, "-I", os.path.realpath(__file__), "open", rid])
    except (OSError, ValueError) as e:
        try:
            os.remove(request_path(rid))
        except OSError:
            pass
        out("Refused: %s. Nothing was written." % type(e).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main())
