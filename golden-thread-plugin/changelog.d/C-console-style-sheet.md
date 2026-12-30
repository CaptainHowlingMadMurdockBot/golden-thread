### gt console: user style sheet, variables only

- **New setting `ui_user_css`, off by default (not breaking).** `gt_settings.py set ui_user_css on` turns the style
  sheet on; while it is off the pages are served byte for byte as shipped, carry no `gt-user-css` tag, and `user.css`
  is never opened. It is read on each page load, so changing it needs no restart. It widens nothing and can be set
  from a Claude session or the Settings page like any display setting.
- **Your own colours and sizes, from one file.** With `ui_user_css` on, put CSS variables in `~/.claude/golden-thread/ui/user.css` and the
  Console pages use them on the next page load. Three blocks only: `:root { }` (type scale `--t-sm` to `--t-2xl`
  0.75 to 2.5 rem, spacing `--s1` to `--s6`, corner radius `--r-sm` to `--r-lg`), `html { font-size: 87.5% to 150% }`,
  and `.cl { }` (the Console palette `--c-bg --c-panel --c-fg --c-dim --c-line --c-acc --c-user --c-ok --c-warn --c-bad`,
  `--c-size` 10 to 24 px, `--c-lh` 1.2 to 1.7, `--c-gap` 0 to 0.75 em). Comments are allowed.
- **The server reads it, it does not pass it on.** The file is parsed against a fixed table and the accepted values are
  written out again from the parsed numbers; your text never reaches the browser. A name that is not in the table or a
  value out of range is ignored (that line only). Any `url()`, `@import` or other `@` rule, expression, selector
  outside the three, quote, escape, markup, hidden or bidirectional character, or a file over 16 KB makes the
  whole file ignored. The Console palette applies only as a full set of ten that keeps text readable (4.5:1 on its
  panel and background); otherwise it is dropped.
- **Not in v1, by design.** The shell colours (`--accent`, `--card`, `--muted` and the rest) are not settable: the
  approval card draws its Allow and Deny buttons from them, and what that card looks like stays out of any user file.
  The workbench frame never gets the sheet. The file is read only if it is a regular file you own (no symlink).
- With the setting on, every page carries `<meta name="gt-user-css" content="...">` with the result: `on`, `on:dropped=N`, `missing`,
  `empty`, `workbench` or `ignored:<reason>` (`forbidden`, `selector`, `grammar`, `duplicate`, `comment`, `char`,
  `size`, `encoding`, `owner`, `not-file`, `internal`). A fault in the parser never breaks a page.
  [tests: test_gt_ui_stylesheet]
