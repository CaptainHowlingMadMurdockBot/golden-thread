  // a local font is offered only when this machine has it (measured, never fetched)
  var fontHere = (function () {
    var c = null, memo = {};
    try { c = document.createElement("canvas").getContext("2d"); } catch (e) { c = null; }
    function w(f) { c.font = "16px " + f; return c.measureText("mmmmmmmmmmlli10OO@#WW").width; }
    return function (name) {
      if (!name) { return true; }
      if (!c) { return true; }
      if (memo[name] === undefined) {
        var q = "\"" + name + "\"";
        memo[name] = w(q + ", monospace") !== w("monospace") || w(q + ", serif") !== w("serif");
      }
      return memo[name];
    };
  })();
  function paintAppearance() {
    var sel = $("cl-p-font");
    if (!sel.options.length) {
      GTCON.FONTS.forEach(function (f) {
        var here = fontHere(f.probe);
        var o = el("option", null, f.label + (here ? "" : " (not installed)"));
        o.value = f.id;
        o.disabled = !here;
        sel.appendChild(o);
      });
    }
    sel.value = prefs.font;
    $("cl-p-size").value = String(prefs.size);
    $("cl-p-size-v").textContent = prefs.size + " px";
    $("cl-p-lh").value = String(prefs.lh);
    $("cl-p-theme").value = prefs.theme;
    $("cl-p-cursor").value = prefs.cursor;
    $("cl-p-density").value = prefs.density;
    $("cl-p-width").value = prefs.width;
    $("cl-p-hl").checked = prefs.hl;
    $("cl-p-lig").checked = prefs.lig;
    $("cl-p-wrap").checked = prefs.wrap;
    $("cl-p-ts").checked = prefs.ts;
    paintWordBoxes();
    paintCardPick();
  }
