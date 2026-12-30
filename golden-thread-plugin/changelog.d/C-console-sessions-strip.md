- **Added: the sessions strip in the gt console (`/gt-strip on|off|toggle`).** A full-width band across the top of the
  Console with one chip per running Claude session (name, state dot, folder), waiting-on-you first, then running, then
  idle; more than eight shows "+N more", which opens the Active View. It is off until asked, kept per browser like the
  gt pane, and has its own close button, a header button whose tooltip counts what is running (warning colour when a
  session waits) and a settings switch ("Sessions strip" in Settings). A click follows the session read-only through the
  existing attach path (`gt_ui_attach.py` is unchanged: it still refuses during a permission prompt and in bypass
  mode); ticking "type into it" lets what you type go to a terminal session you own; a background (drone) session is
  followed only. [tests: test_gt_ui_console]
