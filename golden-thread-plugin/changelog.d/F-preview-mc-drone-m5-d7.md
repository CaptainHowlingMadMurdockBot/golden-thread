- **Preview: the worker (M5) and the Postgres Docker guest (D7).** These ship in 0.23.0 as a preview.
  Do not use them unattended. Known limits, each stated once:
  - **The worker (M5).** The gaps this entry listed before are fixed; see the entry "the M5 worker and chain now do what
    their docs say" for what changed and what is still limited. In short: `accept_cmd` now runs in the write-mode sandbox or not at all, a climb runs the next
    engine of the ladder, spend is priced from the engine's own usage, `budget_usd` caps a unit (reserved before each
    call, settled after), an answered or finished job can run again with the old answer kept in `history/`, the
    viability reviewer is never the maker, and a chain with no `accept` step is refused. Nothing was run against a hosted
    engine, and the farm refuses every hosted row, so no money can move yet.
  - **Postgres Docker guest (D7).** Nothing here was run against real Docker. Unverified: the guest's reaping of killed
    stray processes (the code stops its wait loop at the first process still running, so the strays check is expected to
    fail, which is safe), whether `docker cp -a` under `--user 10001` keeps root ownership, the seccomp profile, the dpkg
    list and the OSV results. `vet` loads the scanner from the newest `golden-thread/<version>/` folder in the tree, so a
    planted newer folder is used. The container has no disk cap. `check-lock` pins the data files, not the code of the
    build steps. An infrastructure error counts as a builder strike.
  - **After the fix pass (intended, not yet true when this was written):** `failing_first` runs inside the guest or is
    refused. Today `gt_review_loop.py` runs it as a plain pytest on the host.
- **Drone control.** Known limits: The drone's permission mode is set by the harness; see the other entries in this changelog for
    what it is. On `claude` 2.1.330 the reviewer measured that a drone could not write its own `mc/units/<unit>/result.md`:
    the unit's own folder gets a `Write(...)` rule, and that CLI checks `Edit(...)` rules for writes. A drone then fails
    acceptance and three failures raise a stop. If a later entry says this is fixed, that entry is right. `--max-turns`
    is not passed; turns are counted only after the run. Two of the 13 drone window tests fail (a test problem: each
    opens the run window twice).
