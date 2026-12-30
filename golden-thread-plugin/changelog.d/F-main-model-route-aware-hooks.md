- **Changed: hooks that assume Claude step aside on another main model.** When the session's model is served on this
  machine and is not a Claude one, the cache-expiry guard does not arm or block, and the agent-model hook leaves out
  its Claude model advice, notes and downgrades (it still fills a slot for an unnamed agent). No guard or gate changes.
