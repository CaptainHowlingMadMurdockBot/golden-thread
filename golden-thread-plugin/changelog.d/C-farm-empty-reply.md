- **Fixed: one empty hosted reply no longer stops a farm calibration.** A reply whose message has no `content` is an empty answer: in a
  security-review run it counts as a miss and the run goes on, and the output names the finish reason and the tokens. A reply with no
  message at all is a miss too after the first file; on the first file the run still stops, but says the call was sent and books its
  tokens instead of "nothing was spent". `broker_send` now keeps the tokens and finish reason of a reply it cannot read.
  If every reply that came back had no text, nothing is stored, the tokens are booked and any earlier verdict stands. A ladder try or
  opinion whose answer could not be read keeps its tokens on the ledger line, and a direct send of a reply with no message is `http 0`.
