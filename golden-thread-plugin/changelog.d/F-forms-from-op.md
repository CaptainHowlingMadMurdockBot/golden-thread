- **Added: `gt_form.py from-op` and `from-schema` make a form from a LOTR op or a JSON Schema.** Give `from-op` one op
  as a JSON file (`{connection, op, params}`, an entry of `lotr ops CONN --all`) or `from-schema` an object schema (an
  MCP tool's input schema) and get a format-1 definition that has passed the form check, printed or written to a new
  file; nothing is saved, enabled or run. Text, date, long text, whole and decimal numbers, yes/no and short safe
  choice lists map to their own field types; lists, objects and anything open become one raw JSON field, whose answer
  must parse as JSON of the right kind (new `raw_json`). Properties named like a key, a token or a password are never
  made fields; LOTR asks for those itself. Over 40 fields or 32 KiB, the required fields stay and the rest fold into one
  `more` JSON field; a required property is never dropped.
- **Added: forms record where they came from** (`source`: op or schema, the connection and op, and a hash of the call's
  shape), and a field can carry `maps_to` (the op's own name when the id had to be changed) and `stale`. `--merge
  EXISTING` regenerates after an op changes: your labels, help, defaults and order stay, new fields come last, changed
  or removed fields are marked stale, and a result missing a required field is refused. `--disabled` writes a bundle for
  the existing `import` (it lands disabled) and `adopt`, so a generated draft is inert until you read and adopt it.
- **Changed: a form's `source` from an op or a schema must say `untrusted: true`.** `from-op` always writes it (it no
  longer follows the op file's own `untrusted`), and the form check refuses an op or schema source without it.
