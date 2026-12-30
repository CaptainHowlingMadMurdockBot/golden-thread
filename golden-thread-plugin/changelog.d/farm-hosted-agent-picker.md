- **Added: engine picker for hosted agent runs (not yet usable end to end).** A run goes only to a signed standing
  engine that is calibrated for `agent-code`, makes tool calls and has a price row, and only when your
  `farm-ladder.tsv` sets `max_level` L2 for `agent-code`. Every run is still held for your approval.
- **Fixed: the approval window showed a held agent run as an ordinary chat request.**
