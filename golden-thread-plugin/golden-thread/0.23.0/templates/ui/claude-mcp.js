// Included into claude.html after claude-cmds.js: /gt-mcp, the read-only MCP server list.
// gt-mcp-pure:begin
var GTMCP = (function () {
  var WORDS = { connected: "connected", failed: "failed", needs_auth: "needs sign-in", disabled: "disabled" };
  function lines(status, data) {
    var no = "The MCP list could not be read: ", s = (data && data.servers) || [];
    if (status !== 200) { return [no + "HTTP " + status + "."]; }
    if (!data.ok) { return [no + data.error + "."]; }
    if (!s.length) { return ["No MCP servers are set up for this folder."]; }
    return ["MCP servers (" + s.length + "):"].concat(s.map(function (x) {
      return (WORDS.hasOwnProperty(x.status) ? WORDS[x.status] : "unknown") + ": " + x.name;
    }));
  }
  return { lines: lines };
})();
// gt-mcp-pure:end
XCMD["x-mcp"] = function () {
  sayStatus("Checking the MCP servers, this can take a while.", true);
  G.read("/api/attach/mcp").then(function (r) { say(GTMCP.lines(r.status, r.data || {})); })
    .catch(function () { say(["The MCP list could not be read: the page could not reach its server."]); });
};
GTCON.CONSOLE_CMDS.push({ cmd: "/gt-mcp", act: "x-mcp", does: "List the MCP servers and their status" });
  // the Appearance menu's way to the colour pickers (Settings, Colours)
  document.getElementById("cl-p-colours").addEventListener("click", function () {
    if (G.up) { G.up({ gt: "open", page: "settings" }); } else { location.href = G.link("settings"); }
  });
