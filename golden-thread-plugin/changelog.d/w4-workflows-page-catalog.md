### Workflows page: the catalog, and `remote` as a terminal-only choice (D8 W4, first part)

- The page data carries a checked slice of the workflow catalog (at most 384 KiB, and never more than the page's
  1 MiB leaves). Suggestions that hold anything a new page workflow may not are dropped.
- The page no longer reads the gateway's registry files; with no catalog it offers your workflows' and starters'
  connections and the refresh command to copy into
  a terminal (the page does not run it).
- The page module's locked-tile list matches the server's, plus `remote`. The farm step's "engine on another
  machine" box is greyed; an edit that adds or changes such a step, or something that feeds it, is not saved from
  the page: the server refuses it before the presence check, by asking the workflow tool itself what the edit would
  turn on (new, read only: `gt_workflow.py edit-gains NAME --from FILE`; `edit-gains` is now a reserved name). The
  same refusal covers every other thing that only the terminal may turn on (a hosted step or what feeds it, a
  weakened security step), which until now was refused only after the presence check. A tool that cannot answer
  refuses the edit.
- The catalog file is read only when it is a regular file within its size cap (a link, a FIFO or a device reads as
  no catalog), so it cannot stall the page.
- The "Read a ticket" quick start takes its action and argument name from the catalog; with no catalog it now sends
  `issueIdOrKey` (the curated Jira `get_issue` argument) instead of `key`.
