### Farm: second opinions (`--pool`, `opinions`) and a trust scale for results

- **`gt_farm_send.py ladder --pool NAME`**, or an `opinions` column (1 to 5) in the ladder table, asks several engines on different
  hosts and reports agreement. Every member must answer, pass the class's check and agree; otherwise the packet goes to the paid
  model (exit 5) and nothing is filed. Two makers agreeing raises confidence; it never replaces a test. Two engines on one host
  refuse the pool before anything is sent. A pool holds at most one hosted engine (the signed manifest's packet engine, asked
  through the broker); a held broker member holds the run (exit 8).
- **Trust of results, 1 to 5**, a per-engine `trust_level` in the service table: derived by default (certified local 4,
  uncertified local 3, calibrated hosted 2, uncalibrated hosted 1; 5 is never derived). Results are labelled "trust N of 5",
  and a workflow approval card names the lowest level among the farm steps it reads. It unlocks nothing by itself.
  Only the owner's table write can raise a level; `--trust-level N` can only lower it for one run.
