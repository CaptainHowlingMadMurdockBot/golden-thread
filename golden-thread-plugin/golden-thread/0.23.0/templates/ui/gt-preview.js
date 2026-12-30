// gt-preview.js (0.23.0): a sample reply, drawn by the console's own answer code (claude-md.js, included before this:
// mdNode and the word lists in use, which the caller sets with mdWordLists). Included into claude.html (the Appearance
// menu) and settings.html (the Colours section). It marks nothing itself.
  // up to two words from each list the person wrote, so their own words are seen; a stored value that is not a word
  // list is not drawn
  function gtPreviewWords(rec) {
    var out = [];
    HOT_IDS.forEach(function (id) {
      var list = rec["words_" + id];
      if (typeof list !== "string" || list.length > 600 || !/^[A-Za-z0-9' ,-]*$/.test(list)) { return; }
      list.split(",").map(function (w) { return w.trim(); }).filter(Boolean).slice(0, 2).forEach(function (w) { out.push(w); });
    });
    return out;
  }
  function gtPreviewText(words) {
    return "## Sample reply\n\nThe run on 2026-01-15 at 14:05 took 3.2 s: 128 tests, 40 MB.\n\n" +
      "2 checks failed, 1 file is missing, 125 passed.\n\n" +
      (words.length ? "Your words: " + words.join(", ") + "." : "Words you add to a highlight list are marked here.") +
      "\n\nRun `git status`, or:\n\n```\ngit log --oneline -3\n```\n\n**What I need from you**\n- Say whether to ship it.";
  }
  function gtPreviewRow(out, kind, glyph, body) {
    var row = el("div", "cl-row" + kind);
    row.appendChild(el("span", "cl-ts", "14:05"));
    row.appendChild(el("span", "cl-gl", glyph));
    row.appendChild(body);
    out.appendChild(row);
  }
  // host: an element this fills again each time; rec: the console's appearance record
  function gtPreview(host, rec) {
    while (host.firstChild) { host.removeChild(host.firstChild); }
    HOT_IDS.forEach(function (id) {               // the colour of each word list, as the console sets it
      var c = rec["color_" + id];
      if (typeof c === "string" && /^#[0-9a-f]{6}$/.test(c)) { host.style.setProperty("--c-h" + id, c); }
      else { host.style.removeProperty("--c-h" + id); }
    });
    var out = el("div", "cl-out"), answer = el("div", "cl-body"), diff = el("pre", "cl-block"), step = el("div", "cl-body");
    gtPreviewRow(out, " k-user", ">", el("div", "cl-body cl-text", "Did the build pass?"));
    answer.appendChild(mdNode(gtPreviewText(gtPreviewWords(rec))));
    gtPreviewRow(out, " k-answer", "●", answer);
    diff.appendChild(el("span", "d-del", "- timeout = 30"));
    diff.appendChild(el("span", "d-add", "+ timeout = 60"));
    step.appendChild(diff);
    gtPreviewRow(out, " k-step", "✓", step);
    host.appendChild(out);
    var more = el("div", "gt-pv-more"), link = el("a", null, "A link");
    link.href = "#";
    link.addEventListener("click", function (ev) { ev.preventDefault(); });
    more.appendChild(link);
    more.appendChild(el("span", "gt-pv-sel", "selected text"));
    more.appendChild(el("mark", "gt-pv-hit", "search match"));
    host.appendChild(more);
    // a sample has nothing to copy
    Array.prototype.forEach.call(host.querySelectorAll(".cl-codecopy"), function (b) { b.parentNode.removeChild(b); });
  }
