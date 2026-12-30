- **Fixed: Gemini 3 sessions through the translator failed on the turn after a tool call.** Gemini 3 signs each
  model step that calls a function (`thoughtSignature` on its first `functionCall` part) and answers 400
  INVALID_ARGUMENT ("Function call is missing a thought_signature") unless the next request carries it back. The
  translator rebuilt every answer with fresh ids and dropped it, so a headless `claude -p` that used a tool died on
  its second request. The translator now remembers each signature by the fresh tool_use id it handed the client, in
  memory only (never on disk, in an answer or in a log; at most 8192 entries and 8 MiB, oldest dropped first), and
  puts it back on that call; parallel calls keep it on the first call only. A call whose signature is not held (the
  daemon restarted, the entry aged out, or the call came from another model) goes back with Gemini's documented
  placeholder on the first call of its step. A signature a client puts on its own tool_use block is never read.
- **Changed: a Gemini refusal now says why.** A non-200 answer from a Gemini-shaped upstream adds the error's own
  `code` and `status` to the translator's error text and its log line, and its `message` too unless the refusal is a
  400 (Google's message for a bad request can quote the request's own bad value, so only the code and status are shown
  for it). A 400 is judged by the HTTP status, `error.code` (a number or a string) or a 400 status word
  (INVALID_ARGUMENT, FAILED_PRECONDITION, OUT_OF_RANGE), in any case and with any padding, so a missing, lower-case,
  padded or numeric status no longer lets the message through. The message is worked in a fixed order so no pattern
  runs on more than about 400 characters (an upstream body can be 32 MiB, and the old order took 10 s on a 32 KB
  message, blocking the translator): the configured key is removed from the whole text; the text is cut to 400
  characters, back to the last space; every character outside printable ASCII is deleted (newlines, look-alike
  letters, combining marks, zero-width and no-break spaces, so none of them can split a token past the patterns) and
  the key removed again; then the patterns remove a JWT, a Bearer or HTTP Basic credential, Google OAuth access and
  refresh tokens and authorization codes (`4/0...`), `AQ.` tokens, anything shaped like a Google key, cookies, URL
  queries, key=value and credential-name: value pairs, dashed tokens (three or more parts of mixed case, joined by both
  `-` and `_`, or with a part mixing letters and digits), any word of 12 or more characters mixing upper case, lower case
  and digits, any word holding a run of 20 letters and digits, and a project number (6 or more digits after "project",
  "project_number" or "projects/", or any standalone number of 10 or more digits); finally it is cut to 300 characters.
  Plain numbers such as `retry after 120000 ms` and UUIDs stay readable. A 1 MB hostile message is scrubbed in a few
  milliseconds. This is a best-effort scrub of Google's own text, not a guarantee: a message can still name a model, a
  field or a quota, and an all-lower-case dashed token with one kind of join stays. Nothing else of the body and no
  header is shown. The OpenAI shape and the ChatGPT plan keep their own wording only.
