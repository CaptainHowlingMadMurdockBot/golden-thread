- **gt-lotr: settings template for two endpoint types, `model` and `generic` (check only; nothing reads it yet).**
  `conn_templates.endpoint_settings` validates a connection's settings and fills in the type's defaults. A requested
  `reply: full` is recorded and never takes effect: the returned reply is always `screened`. No connection field,
  command, health check, limit or signature uses it yet.
