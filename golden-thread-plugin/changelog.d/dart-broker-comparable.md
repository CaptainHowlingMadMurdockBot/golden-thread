- **Changed (approval), gt-farm 0.21.5:** naming an engine on a farm packet is an override only when it is outside
  DART's current comparable set. An engine inside the set (the ones sharing the class's work now) is sent without
  approval whoever's turn it is, and that turn is counted for the engine you named; one outside it is held the same on every retry (before, a held request could go
  unapproved once DART's turn reached the named engine). A class picked by sampling still holds every named engine.
