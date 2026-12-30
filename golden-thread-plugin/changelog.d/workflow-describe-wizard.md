### Workflows: Describe it in words (workflow wizard, first part)

- The new-workflow builder has a **Describe it in words** panel. Write the steps in your own words, or paste notes,
  a checklist or a script; a script on this machine drafts the workflow (no AI is used) and shows what it understood,
  asks about each gap one at a time with a safe default, and opens the draft in the builder. Nothing is saved or run
  from the panel.
- A pasted script is never run: each command becomes a step that waits for you, with the command shown exactly as
  written (up to 2,000 bytes; a longer one, or one holding double braces, is named but not carried).
- A line becomes a step that runs on its own (a gt tool, a connected service action or a local engine) only when you
  pick it on the questions screen. That pick is never written into the description, so a pasted text cannot arrive
  pre-answered.
- New: `POST /api/workflow/describe` ({text, answers} and an optional {answer: {id, value}}; read only, at most 16 KiB
  of text and 64 answers), `gt_workflow_wizard.py describe` and `gt_workflow_describe.py` in gt-workflow,
  and the hint table `templates/hints/describe-hints.json`.
- Not yet: the save-and-schedule screen, coming back to a half-done description, and the local engine's help with
  lines the script cannot read.
