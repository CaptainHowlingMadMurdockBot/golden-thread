- **Added: continue a console or phone session at the terminal.** A session now keeps its conversation by default (it
  starts with `--session-id` and without `--no-session-persistence`), so you can start one from your phone, work in it
  headless, and carry it on in a terminal when you sit down. On the console page, **Continue in terminal** (asks twice,
  because it stops the headless session first so two processes never share one conversation) shows the command to run
  (`cd <folder> && claude --resume <id>`) with a Copy button; `POST /api/session/golive {session_id}` does the stopping.
  At the terminal, `gt_ui.py resume [SESSION_ID] [--print]` runs `claude --resume` for the newest kept session (or the one
  named) in its own folder; it refuses a session that is still running headless and one with no saved transcript. A
  switch before the first message, **Terminal-ready: on/off**, turns the keeping off for that session (the request is
  `"keep": false`). Sessions on a local model or a translator route (Codex, Gemini) keep too, because they run on the same claude
  executable: the command then starts with the session's non-secret environment (loopback address, dummy token, model
  names; checked against the same allow-list as a start, every value quoted), and that engine must be running when you
  resume. A Claude session resumes on the model it started on. A kept session
  runs with the same strict flags as before; only the persistence flag differs, so its transcript is stored under
  `~/.claude/projects/` like any terminal session's. Known gap: the phone page has no Continue button yet; use
  `gt_ui.py resume` at the Mac, after stopping the session from the console's attach list.
