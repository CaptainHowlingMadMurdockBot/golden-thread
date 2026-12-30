- **Added: optional cleaning of fetched text, `fetch_clean` (off by default).** With `fetch_clean on` (`/gt:gt-settings`), `net_fetch` removes
  invisible and zero-width characters (including the tag characters that can smuggle hidden ASCII), control characters other than tab and
  line breaks, HTML comments and `<script>` / `<style>` blocks from a page before it reaches the session, and flags long base64 or hex
  runs (judged after an NFKC look-alike fold; flagged, never decoded or removed). The result gains a `cleaned` entry with counts of what
  was removed and flagged, never the removed text. It is plain code (`gt_webclean.py`, linear time on hostile input): no model, no
  classifier, no network. It is hygiene, not a defence: an instruction written in plain visible words passes through, and the text stays
  untrusted data. The credential scan still runs on the cleaned text, so a key split by an invisible character is still withheld. It
  applies to `net_fetch` only; Claude Code's own WebFetch is not changed, and with the setting off the result is byte-for-byte what it was.
