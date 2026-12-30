- **Fixed (gt-farm): a hosted agent run whose turn is refused keeps its work.** A turn the broker refused (the run's
  spend cap, the daily cap, a network timeout, an open circuit, a per-turn recheck) ended the run with no patch and
  0 steps, though the money was spent. The run now stops there like a never-send stop: it ends `failed`, its reason
  names the refusal's code, and the steps taken and the patch so far are kept. A caller's stop still ends a run at
  once with nothing kept. The run's $1 cap is still a ceiling: a turn whose full estimate would pass it is not sent,
  and the run now ends there with its work instead of losing it.
- **Fixed (gt-farm): the approval window for a hosted agent run shows everything through the one renderer.** The task
  text, test command, globs, paths and other values a session or model could shape are now escaped after a label gt
  writes and wrapped by the renderer at the terminal width, each further row behind its gutter; message text is
  shown behind the renderer's numbered gutter, as for a chat body. Neither a line break nor the terminal's own wrap
  (a value padded to the edge) can start a screen row with text the content chose, a non-ASCII look-alike character
  is named, and a backslash cannot imitate an escape.
- **Changed (gt-farm): the agent-run approval asks for what it approves.** The question is now "Approve ONE hosted
  agent run on ENGINE: F files, B bytes of file content, up to S steps and $C?", counted from the files the run
  holds, and the answer and the Touch ID sheet's preview say the same. The window says plainly that file contents
  are NOT shown (only each file's name, size and hash). It used to ask to "send exactly these N bytes once", where N
  was the size of the file list, not what the run sends.
- **Changed (gt-farm): the hosted agent-run refusal names both ladder cells.** With `public no` now beating a
  `max_level` left in the row, a class whose row says `public no` gets no hosted agent runs; the refusal says to set
  `max_level` L2 and the `public` cell to yes or `-`, instead of only "set max_level L2".
