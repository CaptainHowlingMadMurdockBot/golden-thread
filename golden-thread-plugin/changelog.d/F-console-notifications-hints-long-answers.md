- **Added: notifications in the console.** A gt tool records a notification with `gt_notify.py` (one line, a type and an
  alert level); the console shows it as a dialog in the upper right corner of every page until you press **Dismiss**, and
  records when you did. Four levels (Informational, Warning, Action required, Critical; Warning and above are shown out of
  the box) and twelve types (run started, run complete, step or tile failure, security stop, approval needed, checkpoint
  or parked run, scheduled run parked, budget or spend cap reached, dependency unavailable, shadow invalidated, system
  error, farm held an item for review). Each level and each type is its own on/off setting (`notify_level_*`,
  `notify_type_*`); a notification is shown when both are on. An identical one still waiting is counted, not repeated; one
  repeated within 60 seconds of its dismissal stays away, except a critical one. A message that looks like a credential is
  refused. The workflow engine sends them at its own events.
- **Added: the desktop and the phone get fixed words, never the message.** With `notify_desktop` on (the default), a new
  critical or action-required notification raises a desktop notification when no console page has had the focus for 25
  seconds: "gt: Critical", "Security stop. Open the gt console to read it." A paired phone gets the type and the level
  ("Security stop (critical)") as an alert, once each. `gt_notify.py` is now installed into gt's hooks folder
  (`HOOK_DIR_SCRIPTS`), which is where the phone relay loads it from; before, the phone never saw a notification.
- **Changed: the notification and hint-bar settings are plain preferences.** The seventeen `notify_*` keys, `console_hints`
  and its three figures (`console_hint_context_percent`, `console_hint_idle_minutes`, `console_hint_cost_percent`) change
  from the Settings page with one press: no page unlock while `ui_lock_landing` is off, and no Touch ID dialog. They were
  never security keys, and `gt_settings.py set` never asked for a person for them. Every other setting the page can change
  (`ui_claude_requests`, `ui_lock_landing`, `ui_unlock_minutes`, `farm_first`, `ui_session_model`) keeps its presence
  check bound to the change's hash. With `ui_lock_landing` on, a locked page still changes nothing, shows a
  notification's type and level only, and cannot dismiss it.
- **Added: the hint bar.** The Console's title bar shows one short hint when something is worth a look, the first that
  applies: an approval waiting, a job that needs you or looks stuck, the context filling up, many messages since the last
  clear, cost near its cap, slow thinking on a local model, a long idle. A hint never blocks or acts; its x hides it until
  a different one applies; `console_hints off` silences them all. The phone page shows the same hint as a one-line banner,
  in fixed words without the figures.
- **Added: long answers read in parts.** An answer of more than 40 lines with at least two headed sections is drawn as its
  opening text and one fold per section, with **Expand all** and **Collapse all**; the closing sections that ask
  something of you start open, and **Copy** takes the whole answer. The phone page draws it the same way. At the Minimal
  level an answer opens with the answer itself (its first paragraphs, first table, key facts and closing question), and
  **Show the rest** says how many more lines there are.
- **Fixed: Minimal hid the closing question of an answer that had no closing section.** The question was looked for in the
  whole answer instead of in what Minimal shows, so it sat behind **Show the rest**. It is now always in sight, once.
- **Fixed: a console tab could read "1 of 1 consoles open".** There is no console cap, but the workbench's message to a
  console frame turned "no limit" (0) into 1, so the frame switched off its New session button and the Sessions list's
  **Continue** while one session was live.
- **Fixed: Forget the phone could leave the phone's feed file behind.** The relay was told to stop only after the phone's
  files were deleted, and was never waited for, so a relay cycle in flight wrote the file back. The relay is now stopped
  and its cycle waited for (at most 10 seconds) before anything is deleted, a new relay cannot start in between, and
  turning the relay off answers once it has stopped.
- **Fixed: the workflow edit preview could miss a lost approval.** The console compared its own copy of the step fields an
  approval binds, so an edit that changed only the type, required, default or choices of an input a write step reads said
  nothing, and the approval was then dropped at save. The preview now asks the workflow engine itself (its
  `approval_status`, `approval_inputs`) what the edit will do to each approval and says so: the step changed, an input it
  reads changed, the step is gone, or the approval was already void.
- **Fixed: a loop's redesign body is read by the Workflows page and its data.** A shell step in `redesign.body` is the same
  locked tile as one in the body, its step ids count as taken, a redesign the page cannot read or show keeps the workflow
  at the terminal, and a workflow step there makes it a chain.
- **Fixed: the console nulled deeply nested values in silence.** Every reply is cleaned before it leaves the server, and
  the cleaner replaced anything nested more than 12 levels deep with null. On the Workflows page that nulled a step's
  nested `when`, a loop's redesign and other deep values, and a save from the page then wrote the nulls. A value now
  travels whole down to 64 levels; an object or list deeper than that is replaced by the words "(not shown: nested more
  than 64 levels deep)", never by null. A workflow whose own JSON nests more than 40 levels is shown but not offered for
  editing ("too deep to edit here"), and a workflow text that holds those words is refused at save.
