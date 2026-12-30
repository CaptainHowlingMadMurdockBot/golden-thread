- **BREAKING, gt-farm: second opinions come from different makers** (DART A4, G5). `ladder --pool NAME`, and a task
  class with `opinions` 2 or more, ask at most one engine per maker (DART's spread), still one per host, in the ladder's
  order. The spread only takes engines out: every one asked has already passed the trust, clearance and level checks.
  - An engine whose maker is not known is no longer asked. Set the row's `maker` or `origin` cell; a packager
    (`mlx-community`, `unsloth`, ...) is not a maker.
  - With fewer makers than asked, what exists is asked, the number missing is said (`opinions.asked`,
    `opinions.missing`) and the packet goes to Claude. Before, two engines of one maker could agree and be accepted.
  - The broker's DART picks the engine behind a hosted member, so the answer's maker is checked again: one already
    among the others is not a second opinion.
