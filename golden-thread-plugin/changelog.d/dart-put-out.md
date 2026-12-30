- **DART tells "down" from "out"** (G4, sampled classes only; nothing is opted in by default). An engine's grade window
  for a class now starts at its latest calibration pass for that class. Under 10 grades, or on or over the bar, it is
  only *down*: out of the picks its draw misses, with the occasional open draw. Under the bar with 10 or more grades it
  is *out*: no draw at all, a local engine too, later grades do not undo it, and only passing calibration for the class
  again brings it back. `gt_farm_next.py report` says which engines are put out by their grades.
- Calibration now stamps each class it measures with `measured_at` (UTC). A class carried over into a newer record
  keeps its own time, so a standard calibration does not bring back an engine put out on a paid kind such as
  `agent-code`. A record from before the stamp is dated by its test block or its own time.
