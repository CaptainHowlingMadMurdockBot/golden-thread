- **Added: `dart.pick_mode`**: how DART chooses among the engines that pass every filter: `balanced` (default, as
  before), `cheapest` (cost per passed job), `best` (quality, price breaks ties), `spread` (turns by headroom across
  every engine over the bar) or `fastest` (ledger time per passed job; balanced when there is no timing), with
  `CLASS=MODE` per task class. No mode lifts a filter. Each pick says its mode and why. Under `spread`, any engine over
  the bar that a request names counts as comparable.
