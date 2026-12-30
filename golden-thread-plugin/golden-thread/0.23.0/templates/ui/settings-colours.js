// settings-colours.js (0.23.0; owner, 2026-12-01): the Colours section of the Settings page. Included into
// settings.html after claude-md.js and gt-preview.js. The colours are read and written only by GTCOL (gt-colours.js,
// in every page); this draws one row per item, the warnings and the preview. Nothing changes unless a colour is picked.
  var colours = (function () {
    var box = $("st-colours"), preview = $("st-col-preview");
    if (!box || !window.GTCOL) { return null; }
    var probe = el("div", "cl gt-plain"), rows = {};
    probe.hidden = true;
    box.appendChild(probe);
    function say(text) { $("st-col-say").textContent = text; }
    GTCOL.ITEMS.forEach(function (item) {
      var id = "st-col-" + item.id, row = el("div", "st-col-row"), label = el("label", null, item.label), pick = el("input");
      var state = el("span", "muted st-col-state"), back = el("button", null, "Back to the theme colour");
      var warn = el("p", "st-col-warn");
      row.setAttribute("data-tint-row", item.id);
      label.htmlFor = pick.id = id;
      pick.type = "color";
      pick.setAttribute("aria-describedby", id + "-warn");
      back.type = "button";
      back.setAttribute("aria-label", item.label + ": back to the theme colour");
      warn.id = id + "-warn";
      warn.setAttribute("aria-live", "polite");
      function take() {
        if (GTCOL.set(item.id, pick.value)) { say(""); paint(); } else { say("This browser did not keep the colour."); }
      }
      pick.addEventListener("input", take);       // the row's elements stay: the picker stays open while it moves
      pick.addEventListener("change", take);
      back.addEventListener("click", function () {
        say(GTCOL.set(item.id, "") ? item.label + " is the theme colour again." : "This browser did not keep the colour.");
        paint();
        pick.focus();
      });
      [label, pick, state, back, warn].forEach(function (n) { row.appendChild(n); });
      $(item.more ? "st-col-rest" : "st-col-main").appendChild(row);
      rows[item.id] = { pick: pick, state: state, back: back, warn: warn };
    });
    function paint() {
      var rec = GTCOL.record(), own = GTCOL.chosen(rec);
      var look = ["auto", "dark", "light", "soft", "contrast"].indexOf(rec.theme) >= 0 ? rec.theme : "auto";
      probe.setAttribute("data-theme", look);
      preview.setAttribute("data-theme", look);
      preview.classList.toggle("nohl", rec.hl === false);
      var theme = GTCOL.theme(probe), warned = GTCOL.warnings(own, theme);
      GTCOL.ITEMS.forEach(function (item) {
        var r = rows[item.id], now = own[item.id] || theme.console[item.id];
        if (now) { r.pick.value = now; }
        r.state.textContent = own[item.id] || "Theme colour";
        r.back.hidden = !own[item.id];
        r.warn.textContent = warned[item.id] || "";
        r.warn.hidden = !warned[item.id];
      });
      mdWordLists(HOT_IDS.map(function (i) {
        var w = rec["words_" + i];
        return typeof w === "string" && w.length <= 600 && /^[A-Za-z0-9' ,-]*$/.test(w) ? w : "";
      }));
      gtPreview(preview, rec);
      applyFilter();
    }
    $("st-col-reset").addEventListener("click", function () {
      say(GTCOL.reset() ? "Every colour is the theme's again." : "This browser did not keep the colour.");
      paint();
    });
    // shown unless a search or a filter is about something else
    var lastQuery = "", lastWhich = "all";
    function filter(query, which) { lastQuery = query; lastWhich = which; applyFilter(); }
    function applyFilter() {
      var query = lastQuery, which = lastWhich;
      var words = "colours colors colour theme " + GTCOL.ITEMS.map(function (i) { return i.label; }).join(" ").toLowerCase();
      var on = which === "all" || which === "console" || (which === "changed" && Object.keys(GTCOL.chosen(GTCOL.record())).length > 0);
      box.hidden = !on || (!!query && words.indexOf(query) < 0);
      // a search that shows the section opens it; an empty query leaves it as the person left it, and nothing closes it
      var all = $("st-col-all");
      if (!box.hidden && query && all) { all.open = true; }
      // a query that matches a "more" colour opens More colours too; nothing closes it
      var more = $("st-col-more");
      if (!box.hidden && query && more && GTCOL.ITEMS.some(function (i) { return i.more && i.label.toLowerCase().indexOf(query) >= 0; })) { more.open = true; }
    }
    // another tab changed the record, or the Mac went light or dark: the values, warnings and preview follow
    window.addEventListener("storage", function (ev) { if (ev.key === GTCOL.KEY || ev.key === null) { paint(); } });
    window.addEventListener("gtlook:merged", function () { paint(); });
    if (window.matchMedia) {
      var dark = window.matchMedia("(prefers-color-scheme: dark)");
      if (dark.addEventListener) { dark.addEventListener("change", paint); }
    }
    paint();
    return { paint: paint, filter: filter };
  })();
