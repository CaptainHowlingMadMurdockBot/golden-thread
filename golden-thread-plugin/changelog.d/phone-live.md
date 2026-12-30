### Phone: GT Live data and the shared look (Mac side)

- A phone paired with `watch,live` can read this Mac's terminal sessions: each session's name and status,
  project, folder, model and recent conversation, in one sealed file the Mac writes only while that phone's page
  is open. New setting `phone_live` (off; locked). Pair again to get it. SECURITY.md section 14 says what leaves
  the Mac and the limits. [tests: test_gt_phone_live, test_gt_live_export, test_gt_live_gate]
- A phone paired with `look` can read and change the look it shares with gt-console. [tests: test_gt_phone_look]
- GT Live's cleaning (the console page too): URL queries are hidden, a cut never leaves part of a word, `~`
  stands for the home folder only at the start of a path. [tests: test_gt_live_export_cleaning]
