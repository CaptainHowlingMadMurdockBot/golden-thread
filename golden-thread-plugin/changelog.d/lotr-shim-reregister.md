- **gt-lotr: `find` and describe register the MCP shim again after it loses its seat.** After `/clear` or an unlock
  authority restart, a session whose first LOTR use was `find` got `mcp_only` until a tool call re-registered it. They
  now register and retry once, as a call does. A second refusal is returned as it is, and they never ask for an unlock.
