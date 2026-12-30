- **Fixed (gt-farm): install no longer stops a farm broker that is too old to say whether it is idle.** A broker
  from before the `retire` request was judged idle from outside (its sockets, with `lsof`) and sent SIGTERM, which
  could end a hosted agent run that was between model turns, or finished and not yet fetched, and lose its result.
  Install and `gt_farm_broker.py stop --if-idle` now leave such a broker running and say so: sends use its old code
  until it exits (900 s idle), or run `gt_farm_broker.py stop` once no agent run is live or unfetched.
