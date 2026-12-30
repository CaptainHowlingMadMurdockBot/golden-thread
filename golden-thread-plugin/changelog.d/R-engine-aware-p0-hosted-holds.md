- **Changed: hosted agent runs are held in 0.23.** `gt_farm_agent.py run` and `farm` (and `farm_task`, which the
  loop's farm build uses through `run`) refuse an agent engine that is not local, with exit 2: nothing is sent to the
  engine and, for `farm`, nothing is reserved against the class budget. `plan` and `--dry-run` name the hold. Local
  agent engines run as before. The calibration runner refuses your own `--tasks` folders on a hosted engine; hosted
  engines are still calibrated on the tasks gt-farm ships. Why: the only thing that stopped a hosted agent run was a
  missing price row, and the price table now carries hosted rows, so the hold is now explicit in code until the
  hosted agent egress protections ship.
- **BREAKING: hosted agent runs are held in 0.23.** A `run` or `farm` call that named a hosted agent engine now exits 2
  with "hosted agent runs are held in this release, until hosted engines have their own egress protections; use a local engine". Use a local agent engine.
- **Note:** a local agent engine must be addressed as 127.0.0.1, localhost or a private IPv4 address. `http://[::1]:PORT` is read as hosted and is held.
