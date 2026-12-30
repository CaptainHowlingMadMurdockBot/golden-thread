### The farm supervisor keeps the broker and LOTR running

- The broker is restarted for as long as the supervisor runs, with a back-off of 1 to 60 seconds.
- After a job is turned away because LOTR is locked, the supervisor asks for the unlock again. After a missed prompt it
  waits for Enter and drops anything typed before it.
- The supervisor starts the installed LOTR daemon when it stops answering (local mode, autostart not turned off).
