- **gt-farm: a typed `no` to "Do you trust <engine>?" is saved, so setup asks once.** It is saved as not trusted: in
  the service table (`trusted: no`), or where your machine can sign, as a signed mark in the farm manifest. It passes
  the same checks a `yes` does (typed code and gt unlock, or `Ready to sign?` and Touch ID or Windows Hello). Only the
  word `no` is saved; empty input, end of input, no terminal and any other word save nothing. The output says how to
  trust that engine later.
