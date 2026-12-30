### gt-farm: the farm broker as a login service (macOS)

- **gt-farm: the farm service (macOS).** The broker can run as a login service with no window. One owner check
  (`gt_farm_open.py`) opens a farm-sending period, 7 days by default (`farm_period_days`); inside it nothing prompts.
  A lockdown ends sending on too many hosted sends, real-key findings, overspend or unknown engine names, and only a
  new period that names it clears it. The service needs a daily spend cap, `gt_farm_service.py off` stops sending at
  once, a watcher alerts on outages, and `gt_doctor` has a `farm-service` row.
