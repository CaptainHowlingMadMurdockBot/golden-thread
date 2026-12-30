## Reading a large PDF

A file rule, not a Core rule: read from this file, not re-injected every turn. Applies in every project.

When asked to read a large PDF (a vendor guide, a manual), the PreToolUse hook blocks the Read tool with a file-too-large error. The hook limits direct file reads so a big file cannot flood context.

How to apply: never Read the PDF directly. Extract the text first with `pdftotext FILE.pdf OUT.txt`, writing OUT.txt into the session scratchpad (not `/tmp`). Find the part you need with `grep -n`, then read it in chunks with Bash `head`, `tail` or `sed -n 'A,Bp'`, or `Read` with `offset` and `limit`. Never read the whole extraction in one call. If `pdftotext` is missing (it comes with poppler), say so and ask.
