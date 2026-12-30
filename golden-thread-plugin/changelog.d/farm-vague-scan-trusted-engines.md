- **Changed (gt-farm): a packet the secrets scan flags only with a vague match goes to your trusted LOCAL engines, not
  only to Claude.** The scan stays. A real key format (a provider token shape, a private key block, any rule of the
  secrets slot) is still refused for every engine, local ones included. A packet flagged ONLY by the generic
  detector (`generic.assigned-credential`) goes to the next local engine you marked trusted that is allowed for its
  task class, on the rotating routes only: `send` (pool, `--service` and `--next`) and `ladder` (and its opinions); with
  none left it is Claude's turn (exit 5). **No hosted engine is ever sent it, trusted or not**, and the broker refuses
  it on every route. Untrusted engines never receive it.
- **Added (gt-farm): `gt_farm_table_write.py set-trust --vault V --services FILE --engine NAME --trusted yes|no`.** At
  your own terminal (typed code, then gt unlock) it writes the new `secrets_trust` cell of one row (it has an effect for a local engine only).
  The cell holds a mark bound to that row's address, model, connection, op and transport, so changing any of them
  ends the trust until you mark it again; a bare `yes` is not trust. It is honoured only from the configured table
  (and this machine's override, where a row there is the one written), and only while those files hold the bytes
  this tool last wrote. set-trust refuses another file, and refuses a table changed outside the tool: review that
  whole with `apply` first, which now shows every line of a file it has not written (escaped, unparsed) and records
  it as yours (a table whose header names a column twice can be repaired that way). Every table write lists the
  engines trusted after it; for a table this tool last wrote it also lists, apart, those the write newly trusts and
  those that stay trusted while their address, model, connection, op or transport changes, and for any other table it
  says every engine listed becomes trusted by the write. set-trust ends with the merged result. A table header that names a column twice is refused by the farm's reader and by the writers.
- **Changed (gt core): the rule id `generic.assigned-credential` is reserved.** gt_registry refuses a pack entry that
  claims it, and a pack entry whose `id` is not a string, as pack problems (the entry is dropped); every other
  detector keeps scanning and redacting.
- Each flagged send is logged in the farm's level log (`flagged send`): engine, rule and line count, never the text. `gt_farm_send.release` now runs the secrets scan for every
  engine. Unchanged: the commit-time scan, the vault write broker's redaction, result redaction, and a scanner that
  cannot run (fails closed). Limit: the generic detector also matches real passwords, and no simple test tells a
  password from an identifier, so a trusted local engine can receive a real password that sits in a flagged line.
