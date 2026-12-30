- **gt-farm: DART can be asked for a strength.** `gt_farm_next.py pick --strength small|mid|top` takes exactly that
  level, never a fallback. Every other engine, and Claude, is listed as out with its reason; an unknown value is
  refused. `spread()` picks engines of different makers and says how many are missing. A maker is the row's `maker`
  column, then `origin`, then the publisher of the model; a GGUF packager is never the maker, so such a row needs one
  of those columns.
