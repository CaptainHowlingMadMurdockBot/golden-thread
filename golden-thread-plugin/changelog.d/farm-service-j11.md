- **Added: `gt_farm_service.py`, the farm broker as a macOS login service** (gt-farm; `install`, `remove`, `off`, `on`,
  `status`, `check`). `install` asks the owner check and is refused without a daily cap or a signed farm manifest;
  `install`, `remove` and `on` do not run from a Claude session. `off` writes `off.json` before it stops the service,
  and neither `off` nor `on` touches the farm period or a lockdown. `check` (the farm-watch job, every 5 minutes) raises
  `farm_service` alerts. Not yet usable: the broker's own service mode is not built, so an installed service does not
  serve.
