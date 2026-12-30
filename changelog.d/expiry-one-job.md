- **macOS: one scheduled job instead of one per idle session.** A single job now checks every 60 seconds for
  sessions that are due and is not rewritten afterwards. Jobs scheduled by an earlier build run once more and remove
  themselves. While a due session is being handled (up to 3 minutes) a new prompt for it is held back with a message
  to send it again. Linux and Windows scheduling is unchanged.
