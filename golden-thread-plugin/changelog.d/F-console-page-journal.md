- **BREAKING: a console page change is refused when the command journal cannot be written.** Setting, preference,
  workflow-edit and new-workflow changes made from the console are now journaled (surface `console-page`) before the
  write, as page wizards already were. If the record cannot be written, the console answers 503 and changes nothing.
