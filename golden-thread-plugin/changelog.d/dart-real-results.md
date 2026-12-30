- **Real job results are now recorded for DART** (E1). gt's job worker (`gt_worker.py`) writes one grade for each draft
  it checks, for a coder unit whose `accept.check` is `tests` and that has an `accept_cmd` (task class `agent-code`).
  The grade comes from what the check found, before the reviewer is asked, never from anything an engine wrote. A fail
  carries whose fault it was: a bad `accept_cmd` or one that could not start is the brief's; no usable box, or the
  box's own trouble, the sandbox's; any other failed check the engine's, a timeout, a signal exit and processes left
  running included. A draft gt cut short before the check is not graded, pass or fail. A grade that cannot be written (sandbox mode denies the farm folder) is said on stderr and in the
  routing log, and the job goes on unchanged. No class is opted in: grades change no pick until the owner adds
  `pick: sampled` to a class.
- Not told apart: a check that fails because the box denied it something, or because the check itself is wrong, exits
  like any failure and is graded as the engine's.
