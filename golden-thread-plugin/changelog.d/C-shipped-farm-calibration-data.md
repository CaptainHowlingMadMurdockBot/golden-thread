- **Added: gt-farm carries calibration data, and it routes ordinary farm work** (`templates/calibration-shipped.json`: 63 model
  entries, per task class a verdict, agreement and probe count, plus the injection result and date; no security-review or agent-code
  results; no machine, engine, address, provider, cost or probe text). Built on the owner's machine by `dev/calibration_bundle.py
  --shipped`, which copies a fixed list of fields and refuses to write when a name matches the private term list, a machine name, the user
  name or an address. `gt_farm_shipped.py` holds the matching rule: model name and version (not the route), and the same quantisation when
  both sides know it (else marked "quantisation unconfirmed").
  An engine with no calibration of your own may now be routed on it: the farm ladder, DART, the local review and the broker's class route
  (farm_packet_submit) use it, always with every result checked (never "take"), and say "Shipped with gt" in the status lines, the engine
  check, the review header and the console. Your own calibration always wins: ANY record of your own for the model (whatever its
  quantisation, however old, whichever classes) turns the shipped data off for it, and so does an own record that cannot be read.
  Limits: an engine known only from shipped data takes no hosted packet above L1, whatever the class's `max_level` says (checked when the
  engine is picked and again at release); shipped data never counts for vault_answer, farm_job, a local row's chat, agent runs,
  security-review or agent-code, and never changes status, trust level or validation.
